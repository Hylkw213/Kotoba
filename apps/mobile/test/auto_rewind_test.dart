import 'dart:convert';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:kotoba_companion/player/logic/auto_rewind.dart';
import 'package:kotoba_companion/player/player_controller.dart';
import 'package:kotoba_companion/player/player_store.dart';
import 'package:kotoba_companion/protocol/text_models.dart';
import 'package:kotoba_companion/screens/listening_settings_screen.dart';
import 'package:kotoba_companion/state/app_state.dart';
import 'package:kotoba_companion/storage/stores.dart';
import 'package:kotoba_companion/player/text_source.dart';
import 'package:kotoba_companion/protocol/book_text.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'player_test.dart' show FakeBackend, download, timeline;

class _Text implements TextSource {
  _Text(this.chunks, this.words);
  final List<TextChunk> chunks;
  final Map<String, List<ChunkWord>> words;
  @override
  Future<List<TextChunk>> loadChunks() async => chunks;
  @override
  Future<List<ChunkWord>?> loadWords(String chunkId) async => words[chunkId];
  @override
  Future<BookText?> loadBookText() async => null;
}

class _App extends AppState {
  _App(SharedPreferences p)
    : super(
        desktopStore: DesktopStore(p),
        credentialStore: MemoryCredentialStore(),
      );
  bool online = true;
  @override
  bool get isConnected => online;
}

Future<void> settle() => Future<void>.delayed(Duration.zero);

void main() {
  group('rewindFor', () {
    test('tiers', () {
      expect(rewindFor(0), 0);
      expect(rewindFor(9999), 0);
      expect(rewindFor(10000), 3000);
      expect(rewindFor(299999), 3000);
      expect(rewindFor(300000), 10000);
      expect(rewindFor(3599999), 10000);
      expect(rewindFor(3600000), 20000);
      expect(rewindFor(0, newSession: true), 20000);
    });
  });

  group('rewindTargetMs', () {
    test('rewinds, clamps to the chapter start and to 0', () {
      expect(rewindTargetMs(positionMs: 17000, rewindMs: 3000), 14000);
      expect(
        rewindTargetMs(
          positionMs: 17000,
          rewindMs: 10000,
          chapterStartMs: 10000,
        ),
        10000,
      );
      expect(rewindTargetMs(positionMs: 2000, rewindMs: 10000), 0);
      expect(rewindTargetMs(positionMs: 0, rewindMs: 10000), isNull);
      expect(rewindTargetMs(positionMs: 5000, rewindMs: 0), isNull);
    });
    test('snap moves earlier only, never out of the chapter', () {
      expect(
        rewindTargetMs(positionMs: 17000, rewindMs: 3000, snap: (_) => 13000),
        13000,
      );
      expect(
        rewindTargetMs(positionMs: 17000, rewindMs: 3000, snap: (_) => 15000),
        14000,
      );
      expect(
        rewindTargetMs(
          positionMs: 17000,
          rewindMs: 3000,
          chapterStartMs: 13500,
          snap: (_) => 12000,
        ),
        13500,
      );
    });
  });

  group('ResumeTracker', () {
    final t0 = DateTime(2026);
    test('fresh rewinds 20 s; paused by duration; moved cancels', () {
      final r = ResumeTracker();
      expect(r.rewindMs(t0), 20000);
      r.playing();
      expect(r.rewindMs(t0), 0);
      r.paused(t0);
      expect(r.rewindMs(t0.add(const Duration(minutes: 6))), 10000);
      r.moved();
      expect(r.rewindMs(t0.add(const Duration(hours: 2))), 0);
    });
    test('a second pause event does not reset the clock', () {
      final r = ResumeTracker()..playing();
      r.paused(t0);
      r.paused(t0.add(const Duration(minutes: 30)));
      expect(r.rewindMs(t0.add(const Duration(minutes: 31))), 10000);
    });
  });

  group('PlayerController wiring', () {
    var clock = DateTime(2026, 1, 1, 12);
    var enabled = true;

    Future<(PlayerController, FakeBackend)> make({
      Map<String, Object> prefs = const {},
      TextSource? text,
    }) async {
      clock = DateTime(2026, 1, 1, 12);
      enabled = true;
      SharedPreferences.setMockInitialValues(prefs);
      final store = PlayerStore(await SharedPreferences.getInstance());
      final b = FakeBackend();
      final c = PlayerController(
        download: download,
        backend: b,
        store: store,
        timeline: timeline,
        now: () => clock,
        autoRewindEnabled: () => enabled,
        textSource: text,
      );
      addTearDown(c.close);
      await c.init();
      return (c, b);
    }

    Future<void> playThenPause(
      PlayerController c,
      FakeBackend b,
      int ms,
    ) async {
      await c.play();
      await settle();
      b.emitPosition(ms);
      await settle();
      await c.pause();
      await settle();
    }

    test('pause 30 s -> 3 s back', () async {
      final (c, b) = await make();
      await playThenPause(c, b, 17000);
      clock = clock.add(const Duration(seconds: 30));
      await c.play();
      expect(b.position, const Duration(milliseconds: 14000));
    });

    test('pause 6 min -> 10 s back, clamped to the chapter start', () async {
      final (c, b) = await make();
      await playThenPause(c, b, 17000);
      clock = clock.add(const Duration(minutes: 6));
      await c.play();
      expect(b.position, const Duration(milliseconds: 10000)); // not 7000
    });

    test('pause under 10 s -> no rewind', () async {
      final (c, b) = await make();
      await playThenPause(c, b, 17000);
      clock = clock.add(const Duration(seconds: 5));
      await c.play();
      expect(b.position, const Duration(milliseconds: 17000));
    });

    test('a seek while paused cancels the rewind', () async {
      final (c, b) = await make();
      await playThenPause(c, b, 17000);
      clock = clock.add(const Duration(minutes: 6));
      await c.seekTo(16000);
      await c.play();
      expect(b.position, const Duration(milliseconds: 16000));
    });

    test('a chapter skip while paused cancels the rewind', () async {
      final (c, b) = await make();
      await playThenPause(c, b, 5000);
      clock = clock.add(const Duration(minutes: 6));
      await c.nextChapter();
      await c.play();
      expect(b.position, const Duration(milliseconds: 10000));
    });

    test('off: no rewind', () async {
      final (c, b) = await make();
      await playThenPause(c, b, 17000);
      enabled = false;
      clock = clock.add(const Duration(hours: 2));
      await c.play();
      expect(b.position, const Duration(milliseconds: 17000));
    });

    test('speed: 3 s of listening at 2x is 6 s of audio', () async {
      final (c, b) = await make(prefs: {'player.speed.e1': 2.0});
      await playThenPause(c, b, 17000);
      clock = clock.add(const Duration(seconds: 30));
      await c.play();
      expect(b.position, const Duration(milliseconds: 11000));
    });

    test(
      'new session at a saved position rewinds 20 s (chapter clamp)',
      () async {
        final (c, b) = await make(
          prefs: {
            'player.pos.e1': jsonEncode({
              'ms': 17000,
              'at': DateTime(2026).millisecondsSinceEpoch,
            }),
          },
        );
        expect(c.positionMs, 17000);
        await c.play();
        expect(b.position, const Duration(milliseconds: 10000));
      },
    );

    test('new session at the very start does not seek', () async {
      final (c, b) = await make();
      await c.play();
      expect(b.position, Duration.zero);
    });

    test(
      'snaps to the start of the sentence when timings are loaded',
      () async {
        // Chunk c3 plays 12000-18000. "Second" (char 16) starts at 1.0 s.
        final chunks = [
          const TextChunk(id: 'c1', index: 0, text: 'Intro.'),
          const TextChunk(id: 'c2', index: 1, text: 'Middle.'),
          const TextChunk(
            id: 'c3',
            index: 2,
            text: 'First sentence. Second one here.',
          ),
        ];
        final words = {
          'c3': const [
            ChunkWord(0, 0.5, 0, 5),
            ChunkWord(0.5, 1.0, 6, 14),
            ChunkWord(1.0, 1.5, 16, 22),
            ChunkWord(1.5, 2.0, 23, 26),
            ChunkWord(2.0, 2.5, 27, 31),
          ],
        };
        final (c, b) = await make(text: _Text(chunks, words));
        await settle();
        await settle();
        c.readAlong!.prefetchWords(['c3']);
        await settle();
        await playThenPause(c, b, 17000);
        clock = clock.add(const Duration(seconds: 30));
        await c.play();
        // 17000 - 3000 = 14000 (2.0 s into c3) -> "Second one here." at 13000.
        expect(b.position, const Duration(milliseconds: 13000));
      },
    );
  });

  group('AutoRewindTile', () {
    Future<_App> pump(
      WidgetTester t, {
      bool online = true,
      Map<String, Object> prefs = const {},
      List<bool>? saved,
    }) async {
      SharedPreferences.setMockInitialValues(prefs);
      final app = _App(await SharedPreferences.getInstance())..online = online;
      await t.pumpWidget(
        MaterialApp(
          home: Scaffold(
            body: AutoRewindTile(app: app, save: (v) async => saved?.add(v)),
          ),
        ),
      );
      return app;
    }

    SwitchListTile tile(WidgetTester t) =>
        t.widget(find.byKey(const Key('auto-rewind')));

    testWidgets('shows the cached value while offline, changeable', (t) async {
      final saved = <bool>[];
      await pump(t, online: false, prefs: {'auto_rewind': false}, saved: saved);
      expect(tile(t).value, isFalse);
      await t.tap(find.byKey(const Key('auto-rewind')));
      await t.pump();
      expect(saved, [true]);
    });

    testWidgets('defaults on and writes toggles when connected', (t) async {
      final saved = <bool>[];
      await pump(t, saved: saved);
      expect(tile(t).value, isTrue);
      await t.tap(find.byKey(const Key('auto-rewind')));
      await t.pump();
      expect(saved, [false]);
    });
  });
}
