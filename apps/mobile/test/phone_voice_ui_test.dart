// The phone voice on screen: its settings, the player's label and offers,
// and books in the Library that only have their text on the phone.
import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:kotoba_companion/app.dart';
import 'package:kotoba_companion/logic/library_cache.dart';
import 'package:kotoba_companion/phone_speaker.dart';
import 'package:kotoba_companion/player/player_controller.dart';
import 'package:kotoba_companion/player/player_host.dart';
import 'package:kotoba_companion/player/player_screen.dart';
import 'package:kotoba_companion/player/player_store.dart';
import 'package:kotoba_companion/player/stream_backend.dart';
import 'package:kotoba_companion/protocol/models.dart';
import 'package:kotoba_companion/screens/phone_voice_screen.dart';
import 'package:kotoba_companion/state/app_state.dart';
import 'package:kotoba_companion/state/phone_voices.dart';
import 'package:kotoba_companion/storage/download.dart';
import 'package:kotoba_companion/widgets/phone_voice_tile.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'library_offline_test.dart' show openLibrary;
import 'phone_voice_test.dart' show part;
import 'player_test.dart' show FakeBackend;
import 'stream_test.dart' show FakeStreamBackend;
import 'support/fake_speaker.dart';
import 'widget_test.dart' show makeDeps;

const _doc = DocSummary(
  id: 'a',
  title: 'Alpha',
  filename: 'alpha.epub',
  format: 'epub',
  status: 'ready',
  hasCover: false,
  language: 'nl',
  textVersion: 1,
);

/// A stream backend that also has the phone voice.
class _Backend extends FakeStreamBackend implements PhoneVoiceBackend {
  final states = StreamController<PhoneVoiceState>.broadcast();
  final switched = <bool>[];
  @override
  PhoneVoiceState phoneVoice = const PhoneVoiceState();
  @override
  Stream<PhoneVoiceState> get phoneVoiceStream => states.stream;
  @override
  bool readsWithPhone(String chunkId) => phoneVoice.inUse;
  @override
  Future<void> useVoice({required bool phone}) async => switched.add(phone);
  void set(PhoneVoiceState s) => states.add(phoneVoice = s);
}

Future<(Deps, PhoneVoices)> _deps(
  FakeSpeaker speaker, {
  ConnStatus status = ConnStatus.searching,
  bool text = true,
}) async {
  final base = await makeDeps(status);
  if (text) {
    // What an earlier connection left.
    final dir = Directory('${base.downloads.baseDir.path}/texts/a')
      ..createSync(recursive: true);
    File(
      '${dir.parent.path}/index.json',
    ).writeAsStringSync(jsonEncode([_doc.toJson()]));
    File(
      '${dir.path}/chunks.json',
    ).writeAsStringSync(jsonEncode([part(0).toJson()]));
  }
  final prefs = await SharedPreferences.getInstance();
  final voices = PhoneVoices(prefs: prefs, speaker: speaker);
  final host = PlayerHost(
    app: base.app,
    store: PlayerStore(prefs),
    phoneVoices: voices,
    texts: base.downloads.texts,
    streamBackendFactory: (_) => _Backend(),
  );
  addTearDown(host.close);
  return (
    Deps(
      app: base.app,
      downloads: base.downloads,
      uploads: base.uploads,
      tracker: base.tracker,
      player: host,
      child: const SizedBox(),
    ),
    voices,
  );
}

/// Lets real file access and the screen take turns until [ok].
Future<void> _pass(WidgetTester t, bool Function() ok) async {
  for (var i = 0; i < 100 && !ok(); i++) {
    await t.runAsync(
      () => Future<void>.delayed(const Duration(milliseconds: 10)),
    );
    await t.pump(const Duration(milliseconds: 50));
  }
}

void main() {
  testWidgets('offline: a book whose text is here is shown and opens', (
    t,
  ) async {
    const dutch = AndroidVoice(id: 'nl', language: 'nl-NL', label: 'Dutch');
    final (d, voices) = await _deps(
      FakeSpeaker(found: const AndroidVoices(hasEngine: true, voices: [dutch])),
    );
    await d.app.desktopStore.saveCachedLibrary(
      encodeLibraryCache([_doc], const []),
    );
    await t.runAsync(() => d.downloads.library.add(_doc));
    await openLibrary(t, d);
    expect(find.text('Alpha'), findsWidgets);
    await t.tap(find.text('Alpha').last);
    await _pass(t, () => find.byType(PlayerScreen).evaluate().isNotEmpty);
    expect(find.byType(PlayerScreen), findsOneWidget);
    await t.runAsync(() => d.player!.close());
    expect(voices.mode, PhoneVoiceMode.auto);
  });

  testWidgets('offline without a voice: says so, with a way to get one', (
    t,
  ) async {
    final speaker = FakeSpeaker(); // English only
    final (d, _) = await _deps(speaker);
    await d.app.desktopStore.saveCachedLibrary(
      encodeLibraryCache([_doc], const []),
    );
    await t.runAsync(() => d.downloads.library.add(_doc));
    await openLibrary(t, d);
    await t.tap(find.text('Alpha').last);
    await t.pumpAndSettle();
    expect(find.byType(PlayerScreen), findsNothing);
    expect(
      find.text('This phone has no offline voice for Dutch.'),
      findsOneWidget,
    );
    await t.tap(find.text('Voices'));
    await t.pump();
    expect(speaker.settingsOpened, 1);
  });

  testWidgets('off: such a book is in the Library, and says the phone voice '
      'is off', (t) async {
    final (d, voices) = await _deps(FakeSpeaker());
    await voices.setMode(PhoneVoiceMode.off);
    await d.app.desktopStore.saveCachedLibrary(
      encodeLibraryCache([_doc], const []),
    );
    await t.runAsync(() => d.downloads.library.add(_doc));
    await openLibrary(t, d);
    await t.tap(find.text('Alpha').last);
    await t.pumpAndSettle();
    expect(find.byType(PlayerScreen), findsNothing);
    expect(find.textContaining('The phone voice is off'), findsOneWidget);
  });

  testWidgets('settings: when, and which voice, with samples', (t) async {
    t.view.physicalSize = const Size(1080, 2400);
    t.view.devicePixelRatio = 2.8125;
    addTearDown(t.view.reset);
    final speaker = FakeSpeaker();
    final sound = FakeBackend();
    phoneVoiceSampleBackend = () => sound;
    final (d, voices) = await _deps(speaker, text: false);
    await t.pumpWidget(
      MaterialApp(
        home: PhoneVoiceScreen(voices: voices, texts: d.downloads.texts),
      ),
    );
    await t.pumpAndSettle();
    // No books yet: the phone's own language.
    expect(find.text('English books'), findsOneWidget);
    expect(voices.voiceFor('en')!.id, 'en-a');
    await t.tap(find.byKey(const Key('phone-voice-en-b')));
    await t.pumpAndSettle();
    expect(voices.voiceFor('en')!.id, 'en-b');

    await t.tap(find.byKey(const Key('phone-voice-en-a-play')));
    await _pass(t, () => sound.playing);
    expect(speaker.said, [sampleSentence('en')]);
    expect(speaker.voiceIds, {'en-a'});
    expect(sound.playing, isTrue);
    expect(voices.voiceFor('en')!.id, 'en-b'); // trying is not choosing

    await t.tap(find.byKey(const Key('phone-voice-mode-off')));
    await t.pumpAndSettle();
    expect(voices.mode, PhoneVoiceMode.off);
    expect(find.byKey(const Key('phone-voice-en-a')), findsNothing);
  });

  testWidgets('the player says who reads, and offers the way back', (t) async {
    t.view.physicalSize = const Size(800, 1800);
    t.view.devicePixelRatio = 1;
    addTearDown(t.view.reset);
    final b = _Backend();
    late PlayerController c;
    await t.runAsync(() async {
      SharedPreferences.setMockInitialValues({});
      c = PlayerController(
        download: Download(
          exportId: 'stream-d1',
          docId: 'd1',
          docTitle: 'Book',
          format: 'stream',
          filename: '',
          path: '',
          sizeBytes: 0,
          downloadedAt: DateTime(2026),
        ),
        backend: b,
        store: PlayerStore(await SharedPreferences.getInstance()),
        knownDoc: _doc,
      );
      await c.init();
    });
    await t.pumpWidget(MaterialApp(home: PlayerScreen(controller: c)));
    await t.pump();
    expect(find.text('Phone voice'), findsNothing);

    b.set(const PhoneVoiceState(inUse: true));
    await t.pump();
    await t.pump();
    expect(find.text('Phone voice'), findsOneWidget);
    expect(find.byKey(const Key('prepared-again')), findsNothing);

    // Heard already: never by itself.
    c.hasPlayed = true;
    b.set(const PhoneVoiceState(inUse: true, preparedAgain: true));
    await t.pump();
    await t.pump();
    expect(b.switched, isEmpty);
    await t.tap(find.text('Switch back'));
    await t.pump();
    expect(b.switched, [false]);

    b.set(const PhoneVoiceState(problem: PhoneVoiceProblem.noVoice));
    await t.pump();
    await t.pump();
    expect(
      find.text('This phone has no offline voice for Dutch.'),
      findsOneWidget,
    );
    await t.runAsync(c.close);
  });

  testWidgets(
    'before anything was heard it goes back to the prepared audio by itself (#292)',
    (t) async {
      final b = _Backend();
      late PlayerController c;
      await t.runAsync(() async {
        SharedPreferences.setMockInitialValues({});
        c = PlayerController(
          download: Download(
            exportId: 'stream-d1',
            docId: 'd1',
            docTitle: 'Book',
            format: 'stream',
            filename: '',
            path: '',
            sizeBytes: 0,
            downloadedAt: DateTime(2026),
          ),
          backend: b,
          store: PlayerStore(await SharedPreferences.getInstance()),
          knownDoc: _doc,
        );
        await c.init();
      });
      await t.pumpWidget(MaterialApp(home: PlayerScreen(controller: c)));
      b.set(const PhoneVoiceState(inUse: true));
      await t.pump();
      expect(find.textContaining('≈'), findsWidgets);
      b.set(const PhoneVoiceState(inUse: true, preparedAgain: true));
      await t.pump();
      await t.pump();
      expect(b.switched, [false]);
      await t.runAsync(c.close);
    },
  );
}
