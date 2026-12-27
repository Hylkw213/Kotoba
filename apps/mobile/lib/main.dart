import 'dart:async';
import 'dart:io';

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:just_audio_media_kit/just_audio_media_kit.dart';
import 'package:path_provider/path_provider.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'app.dart';
import 'platform.dart';
import 'protocol/pair_uri.dart';
import 'player/audio_handler.dart';
import 'player/cover_art.dart';
import 'player/player_host.dart';
import 'player/player_store.dart';
import 'state/voice_choices.dart';
import 'state/app_state.dart';
import 'state/bookmark_repository.dart';
import 'storage/bookmark_store.dart';
import 'storage/listening_store.dart';
import 'state/listening_repository.dart';
import 'player/listening_watcher.dart';
import 'state/download_manager.dart';
import 'state/export_tracker.dart';
import 'state/inbox_manager.dart';
import 'state/phone_voices.dart';
import 'state/phone_translation.dart';
import 'state/reading_settings.dart';
import 'translate/model_store.dart';
import 'phone_speaker.dart';
import 'connect/connect_service.dart';
import 'state/share_receiver.dart';
import 'state/update_checker.dart';
import 'state/upload_manager.dart';
import 'storage/stores.dart';

Future<void> main() => runKotoba();

/// The app. [credentialStore] is for the offline end-to-end test
/// (`integration_test/`), which must not touch the real secure storage.
Future<void> runKotoba({CredentialStore? credentialStore}) async {
  WidgetsFlutterBinding.ensureInitialized();
  // just_audio has no Linux backend of its own; the Linux dev build
  // (`just mobile-linux`) plays through libmpv. Android is unaffected.
  if (Platform.isLinux) JustAudioMediaKit.ensureInitialized(linux: true);
  SystemChrome.setEnabledSystemUIMode(SystemUiMode.edgeToEdge);
  // Independent lookups run together; what the first frame doesn't need
  // (device name, media session) waits until after it.
  final (prefs, base) = await (
    SharedPreferences.getInstance(),
    _baseDir(),
  ).wait;

  final app = AppState(
    desktopStore: DesktopStore(prefs),
    credentialStore: credentialStore ?? SecureCredentialStore(),
    network: PlatformNetworkWatcher(),
  );
  final keepAlive = HoldingKeepAlive(ForegroundKeepAlive(), app.holdListening);
  final downloads = DownloadManager(
    prefs: prefs,
    baseDir: base,
    app: app,
    keepAlive: keepAlive,
    background: PlatformBackgroundAllowance(),
  )..attachLifecycle();
  final uploads = UploadManager(
    queue: UploadQueue(prefs),
    app: app,
    stagingDir: Directory('${base.path}/outbox'),
    keepAlive: keepAlive,
  );
  final notifier = PlatformNotifier();
  final tracker = ExportTracker(
    prefs: prefs,
    app: app,
    downloads: downloads,
    notifier: notifier,
  )..attachLifecycle();
  final inbox = InboxManager(
    app: app,
    downloads: downloads,
    notifier: notifier,
    tracker: tracker,
  );
  final voiceChoices = VoiceChoices(
    prefs: prefs,
    app: app,
    samplesDir: Directory('${base.path}/voice_samples'),
    onSent: (doc) => unawaited(downloads.noteVoice(doc)),
  );
  final reading = ReadingPrefs(prefs);
  final translation = PhoneTranslation(
    prefs: prefs,
    books: downloads.local,
    store: ModelStore(baseDir: base),
    host: () => translationHost(base.path),
    temp: getTemporaryDirectory,
    catalog: () => rootBundle.loadString('assets/firefox_models.json'),
  );
  final player = PlayerHost(
    reading: reading,
    app: app,
    voiceChoices: voiceChoices,
    beforeReopen: (docId) => downloads.books[docId]?.takeNewVoice(),
    store: PlayerStore(prefs),
    chunkStore: downloads.chunkStore,
    texts: downloads.texts,
    local: downloads.local,
    translation: translation,
    phoneVoices: PhoneVoices(prefs: prefs, speaker: PlatformPhoneSpeaker())
      ..attachLifecycle(),
    findDownload: downloads.forExport,
    bookmarks: BookmarkRepository(
      store: BookmarkStore(prefs),
      api: () => app.isConnected ? app.api : null,
      onTransportError: app.noteTransportError,
    ),
    listening: ListeningRepository(
      store: ListeningStore(prefs),
      api: () => app.isConnected ? app.api : null,
      onTransportError: app.noteTransportError,
    ),
    downloadsFor: (docId) => [
      for (final d in downloads.downloads)
        if (d.docId == docId) d,
    ],
  )..attachLifecycle();
  // The place in the book was saved in the old voice's seconds.
  downloads.onNewVoice = (docId) =>
      unawaited(player.store.toSentenceStart(PlayerHost.streamId(docId)));
  ListeningWatcher(
    host: player,
    repository: player.listening!,
    deviceId: () => app.credentials?.deviceId,
  ).start();
  final connect = ConnectService.forApp(
    app: app,
    player: player,
    resendState: player.nowPlaying.onConnected,
    onBookmarksChanged: () => unawaited(player.bookmarks?.sync()),
    onReferenceChanged: player.referenceChanged,
    onLearningChanged: () {
      player.refreshLearning();
      app.bumpLibrary(); // the Learning shelf, and the copy kept offline
    },
    // The computer moved a book's place: the Continue card follows (#246).
    onPositionChanged: app.bumpLibrary,
  )..start();
  player.onStartedPlaying = connect.phoneStartedPlaying;
  final updates = UpdateChecker(prefs: prefs);
  final deps = Deps(
    app: app,
    downloads: downloads,
    uploads: uploads,
    tracker: tracker,
    inbox: inbox,
    player: player,
    connect: connect,
    updates: updates,
    reading: reading,
    translation: translation,
    child: const SizedBox(),
  );

  app.attachLifecycle();
  await app.loadStored();
  unawaited(translation.load());
  runApp(KotobaApp(deps: deps));
  final (name, handler) = await (
    deviceName(),
    _mediaSession(base, downloads, app),
  ).wait;
  app.deviceName = name;
  if (handler != null) {
    // Headset / media-button play with the app not running resumes the last
    // book (the handler waits for these if a press came first).
    handler
      ..resumeLast = player.resumeLast
      ..lastBook = player.lastBook;
    player.attachSession(handler);
  }
  await app.init();
  ShareReceiver(uploads, local: downloads.local)
    ..onMessage = showAppMessage
    ..start();
  updates.start();
  unawaited(_devAutoPair(app));
}

/// Android: app-specific external storage (no storage permission needed).
/// Elsewhere (the Linux dev build) the app-support dir, not ~/Documents.
Future<Directory> _baseDir() async => Platform.isAndroid
    ? (await getExternalStorageDirectory()) ??
          await getApplicationDocumentsDirectory()
    : await getApplicationSupportDirectory();

/// The OS media session (notification, lock screen, headset); null where
/// there is none (in-app playback only).
Future<KotobaAudioHandler?> _mediaSession(
  Directory base,
  DownloadManager downloads,
  AppState app,
) async {
  try {
    return await KotobaAudioHandler.init(
      coverArt: (docId) => coverArtUri(
        docId: docId,
        saved: downloads.coverFile(docId),
        cacheDir: Directory('${base.path}/art'),
        api: () => app.isConnected ? app.api : null,
      ),
    );
  } catch (_) {
    return null;
  }
}

/// Dev builds only (`scripts/mobile-linux.sh` passes it): pairs with the
/// desktop in `--dart-define=KOTOBA_PAIR_URI=kotoba-pair:?...` unless this
/// app is already paired with that desktop, so a dev run never starts on the
/// pairing screen. Unset in every release build.
Future<void> _devAutoPair(AppState app) async {
  const raw = String.fromEnvironment('KOTOBA_PAIR_URI');
  if (raw.isEmpty) return;
  try {
    final uri = PairUri.parse(raw);
    if (app.isPaired && app.desktop?.fp == uri.fp) return;
    await app.pair(uri);
  } catch (e) {
    debugPrint('dev auto-pair failed: $e');
  }
}
