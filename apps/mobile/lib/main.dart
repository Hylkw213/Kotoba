import 'dart:async';
import 'dart:io';

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:path_provider/path_provider.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'app.dart';
import 'platform.dart';
import 'player/audio_handler.dart';
import 'player/cover_art.dart';
import 'player/player_host.dart';
import 'player/player_store.dart';
import 'state/app_state.dart';
import 'state/bookmark_repository.dart';
import 'storage/bookmark_store.dart';
import 'storage/listening_store.dart';
import 'state/listening_repository.dart';
import 'player/listening_watcher.dart';
import 'state/download_manager.dart';
import 'state/export_tracker.dart';
import 'state/inbox_manager.dart';
import 'connect/connect_service.dart';
import 'state/share_receiver.dart';
import 'state/upload_manager.dart';
import 'storage/stores.dart';

Future<void> main() async {
  WidgetsFlutterBinding.ensureInitialized();
  SystemChrome.setEnabledSystemUIMode(SystemUiMode.edgeToEdge);
  final prefs = await SharedPreferences.getInstance();
  // App-specific external storage: no storage permission needed.
  final Directory base =
      (await getExternalStorageDirectory()) ??
      await getApplicationDocumentsDirectory();

  final app = AppState(
    desktopStore: DesktopStore(prefs),
    credentialStore: SecureCredentialStore(),
    deviceName: await deviceName(),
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
  KotobaAudioHandler? handler;
  try {
    handler = await KotobaAudioHandler.init(
      coverArt: (docId) => coverArtUri(
        docId: docId,
        saved: downloads.coverFile(docId),
        cacheDir: Directory('${base.path}/art'),
        api: () => app.isConnected ? app.api : null,
      ),
    );
  } catch (_) {
    // No media session (e.g. unsupported platform): in-app playback only.
  }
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
  final player = PlayerHost(
    app: app,
    store: PlayerStore(prefs),
    session: handler,
    chunkStore: downloads.chunkStore,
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
  )..start();
  player.onStartedPlaying = connect.phoneStartedPlaying;
  final deps = Deps(
    app: app,
    downloads: downloads,
    uploads: uploads,
    tracker: tracker,
    inbox: inbox,
    player: player,
    connect: connect,
    child: const SizedBox(),
  );

  app.attachLifecycle();
  await app.loadStored();
  // Headset / media-button play with the app not running resumes the last book.
  handler?.resumeLast = player.resumeLast;
  handler?.lastBook = player.lastBook;
  runApp(KotobaApp(deps: deps));
  await app.init();
  ShareReceiver(uploads).start();
}
