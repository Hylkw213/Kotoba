// Listening modes for language learners (#325): a pause after each sentence,
// saying it again, reading its translation.
import 'dart:async';
import 'dart:io';

import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:kotoba_companion/player/audio_handler.dart';
import 'package:kotoba_companion/player/learner_listening.dart';
import 'package:kotoba_companion/player/learning_model.dart';
import 'package:kotoba_companion/player/logic/pacing.dart';
import 'package:kotoba_companion/player/player_controller.dart';
import 'package:kotoba_companion/player/player_store.dart';
import 'package:kotoba_companion/player/text_source.dart';
import 'package:kotoba_companion/protocol/book_text.dart';
import 'package:kotoba_companion/protocol/kotoba_api.dart';
import 'package:kotoba_companion/protocol/learning.dart';
import 'package:kotoba_companion/protocol/models.dart';
import 'package:kotoba_companion/protocol/text_models.dart';
import 'package:kotoba_companion/state/reading_settings.dart';
import 'package:kotoba_companion/storage/download.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'player_test.dart' show FakeBackend;

/// "One two." for two seconds, then "Three four." for three.
class _Text implements TextSource {
  @override
  Future<List<TextChunk>> loadChunks() async => const [
    TextChunk(
      id: 'c0',
      index: 0,
      text: 'One two. Three four.',
      sentenceIds: ['s0', 's1'],
      charStart: 0,
      charEnd: 20,
    ),
  ];
  @override
  Future<List<ChunkWord>?> loadWords(String chunkId) async => const [
    ChunkWord(0, 1, 0, 3, exact: true),
    ChunkWord(1, 2, 4, 8, exact: true),
    ChunkWord(2, 3.5, 9, 14, exact: true),
    ChunkWord(3.5, 5, 15, 20, exact: true),
  ];
  @override
  Future<BookText?> loadBookText() async => BookText.fromTextJson({
    'chapters': <Object>[],
    'blocks': [
      {
        'id': 'b',
        'kind': 'text',
        'text': 'One two. Three four.',
        'char_start': 0,
        'char_end': 20,
        'sentences': [
          {'id': 's0', 'char_start': 0, 'char_end': 8},
          {'id': 's1', 'char_start': 9, 'char_end': 20},
        ],
      },
    ],
  });
}

/// One sentence in two parts of two seconds, then another.
class _Split implements TextSource {
  @override
  Future<List<TextChunk>> loadChunks() async => const [
    TextChunk(
      id: 'c0',
      index: 0,
      text: 'One two,',
      sentenceIds: ['s0'],
      charStart: 0,
      charEnd: 8,
    ),
    TextChunk(
      id: 'c1',
      index: 1,
      text: 'three.',
      sentenceIds: ['s0'],
      charStart: 9,
      charEnd: 15,
    ),
    TextChunk(
      id: 'c2',
      index: 2,
      text: 'Four.',
      sentenceIds: ['s1'],
      charStart: 16,
      charEnd: 21,
    ),
  ];
  @override
  Future<List<ChunkWord>?> loadWords(String chunkId) async => switch (chunkId) {
    'c0' => const [
      ChunkWord(0, 1, 0, 3, exact: true),
      ChunkWord(1, 2, 4, 8, exact: true),
    ],
    'c1' => const [ChunkWord(0, 2, 0, 6, exact: true)],
    _ => const [ChunkWord(0, 1, 0, 5, exact: true)],
  };
  @override
  Future<BookText?> loadBookText() async => BookText.fromTextJson({
    'chapters': <Object>[],
    'blocks': [
      {
        'id': 'b',
        'kind': 'text',
        'text': 'One two, three. Four.',
        'char_start': 0,
        'char_end': 21,
        'sentences': [
          {'id': 's0', 'char_start': 0, 'char_end': 15},
          {'id': 's1', 'char_start': 16, 'char_end': 21},
        ],
      },
    ],
  });
}

class _Api extends Fake implements KotobaApi {
  int status = 200;
  final said = <String>[];
  @override
  Future<ReferenceText?> getReferenceText(String docId) async =>
      const ReferenceText(
        language: 'nl',
        machine: false,
        matches: [
          (sentences: ['s0'], text: 'Een twee.'),
        ],
      );
  @override
  Future<Uint8List> say(String language, String text, {String? docId}) async {
    said.add(text);
    if (status != 200) throw ApiException(status, '');
    return Uint8List(1);
  }
}

void main() {
  late FakeBackend b;
  late PlayerController c;
  late _Api api;
  late LearnerListening l;
  bool noVoice = false;
  late FakeBackend clip;
  late StreamController<void> taken;

  Future<void> open(
    WidgetTester t,
    ReadingSettings s, {
    int sayStatus = 200,
    TextSource? text,
  }) async {
    taken = StreamController<void>.broadcast();
    SharedPreferences.setMockInitialValues({});
    b = FakeBackend()..duration = const Duration(seconds: 5);
    api = _Api()..status = sayStatus;
    noVoice = false;
    final learning = LearningModel(
      docId: 'd1',
      api: () => api,
      language: () => 'en',
    );
    l = LearnerListening(
      learning: learning,
      settings: () => s,
      onNoVoice: () => noVoice = true,
      clipBackend: () => clip = FakeBackend(),
      soundTaken: taken.stream,
    );
    c = PlayerController(
      download: Download(
        exportId: 'e1',
        docId: 'd1',
        docTitle: 'Book',
        format: 'm4b',
        filename: 'm.m4b',
        path: '/nonexistent/m.m4b',
        sizeBytes: 1,
        downloadedAt: DateTime(2026),
      ),
      backend: b,
      store: PlayerStore(await SharedPreferences.getInstance()),
      timeline: Timeline(
        exportId: 'e1',
        docId: 'd1',
        durationMs: 5000,
        chapters: const [],
        segments: text == null
            ? const [TimelineSegment('c0', 's0', 0, 5000)]
            : const [
                TimelineSegment('c0', 's0', 0, 2000),
                TimelineSegment('c1', 's0', 2000, 4000),
                TimelineSegment('c2', 's1', 4000, 5000),
              ],
      ),
      textSource: text ?? _Text(),
      learning: learning,
      listening: l,
    );
    addTearDown(c.close);
    await c.init();
    await t.pump(const Duration(milliseconds: 10));
    await c.play();
    b.emitPosition(100);
    await t.pump(const Duration(milliseconds: 10));
    b.emitPosition(110); // the words' times are here now
    await t.pump(const Duration(milliseconds: 10));
  }

  /// Plays on to just past [ms], as a player that reports 5 times a second.
  Future<void> playTo(WidgetTester t, int ms) async {
    // Ends too when it goes back by itself.
    for (var last = -1; b.playing && c.positionMs > last && last < ms;) {
      last = c.positionMs;
      b.emitPosition((c.positionMs + (200 * b.speed).round()).clamp(0, ms));
      await t.pump(const Duration(milliseconds: 1));
      await t.pump(const Duration(milliseconds: 199));
    }
  }

  /// The turtle button, which can wait for the words' times.
  Future<void> press(WidgetTester t) async {
    final said = l.saySlowly();
    await t.pump(const Duration(milliseconds: 150));
    await said;
  }

  testWidgets('a pause after the sentence, then on by itself', (t) async {
    await open(t, const ReadingSettings(pauseAfter: PauseAfter.short));
    await playTo(t, 1900);
    expect(b.playing, isFalse);
    expect(c.playing, isTrue, reason: 'the player still shows playing');
    await t.pump(const Duration(seconds: 1));
    expect(b.playing, isFalse);
    await t.pump(const Duration(milliseconds: 1100));
    expect(b.playing, isTrue);
  });

  testWidgets('the sleep timer fades the translation too', (t) async {
    final dir = Directory.systemTemp.createTempSync('kotoba_clip');
    addTearDown(() => dir.deleteSync(recursive: true));
    t.binding.defaultBinaryMessenger.setMockMethodCallHandler(
      const MethodChannel('plugins.flutter.io/path_provider'),
      (_) async => dir.path,
    );
    await open(t, const ReadingSettings(bilingual: true));
    for (var i = 0; i < 10; i++) {
      await t.runAsync(
        () => Future<void>.delayed(const Duration(milliseconds: 10)),
      );
      await t.pump();
    }
    c.setSleepAfter(const Duration(seconds: 5));
    await playTo(t, 1900);
    await t.pump(const Duration(milliseconds: 300));
    expect(clip.volume, lessThan(0.6));
    c.cancelSleep();
    expect(clip.volume, 1);
    await c.pause();
    await t.pump(const Duration(minutes: 1));
  });

  testWidgets('Pause in such a pause stops for real', (t) async {
    await open(t, const ReadingSettings(pauseAfter: PauseAfter.length));
    await playTo(t, 1900);
    await c.pause();
    expect(c.playing, isFalse);
    await t.pump(const Duration(seconds: 10));
    expect(b.playing, isFalse);
  });

  testWidgets('each sentence twice, not over and over', (t) async {
    await open(t, const ReadingSettings(repeat: 2));
    await playTo(t, 1900);
    await t.pump(const Duration(milliseconds: 100));
    expect(b.position, Duration.zero);
    // A position from just before the jump comes in late.
    b.emitPosition(2050);
    await t.pump();
    b.emitPosition(50);
    await playTo(t, 2400);
    expect(c.positionMs, greaterThan(2000));
  });

  testWidgets('until Play: waits at the place to go on from', (t) async {
    await open(
      t,
      const ReadingSettings(repeat: 2, pauseAfter: PauseAfter.untilPlay),
    );
    await playTo(t, 1900);
    await t.pump();
    expect(c.playing, isFalse);
    expect(c.positionMs, 0);
  });

  testWidgets('off, or in a book that is not learned from: nothing', (t) async {
    await open(t, const ReadingSettings());
    await playTo(t, 2400);
    expect(c.positionMs, 2400);
  });

  testWidgets('without a voice for the translation it says so and reads on', (
    t,
  ) async {
    await open(t, const ReadingSettings(bilingual: true), sayStatus: 409);
    await c.seekTo(100);
    await playTo(t, 1900);
    await t.pump(const Duration(milliseconds: 50));
    expect(api.said, isNotEmpty);
    expect(noVoice, isTrue);
    expect(b.playing, isTrue);
  });

  testWidgets('a slow pace only slows the voice: it is never silent', (
    t,
  ) async {
    await open(t, const ReadingSettings(paces: {'en': Pace.slowest}));
    expect(b.speed, 0.6);
    for (final ms in [700, 1400, 1960, 2400]) {
      await playTo(t, ms);
      expect(b.playing, isTrue, reason: 'at $ms ms');
    }
    expect((c.positionMs, b.speed), (2400, 0.6));
    expect(c.speed, 1, reason: "the user's own choice stays");
  });

  testWidgets('the turtle: slowly, once more slower still, then on', (t) async {
    await open(t, const ReadingSettings());
    b.emitPosition(1500);
    await t.pump(const Duration(milliseconds: 10));
    await press(t);
    expect(l.turtle.value?.how, Turtle.slow);
    expect((b.speed, b.position), (0.7, Duration.zero));
    await t.pump(const Duration(milliseconds: 10));
    await press(t);
    expect(l.turtle.value?.how, Turtle.slower);
    expect(b.speed, 0.5);
    await playTo(t, 1400);
    expect(b.playing, isTrue);
    await press(t);
    expect(l.turtle.value?.how, Turtle.slow);
    expect((b.playing, b.position), (true, Duration.zero));
    await playTo(t, 1400);
    await playTo(t, 2400);
    expect(l.turtle.value, isNull);
    expect((b.playing, b.speed), (true, 1));
  });

  testWidgets('the turtle waits for the times of the words', (t) async {
    await open(t, const ReadingSettings());
    c.readAlong!.forgetWords();
    b.emitPosition(1500);
    final said = l.saySlowly();
    await t.pump(const Duration(milliseconds: 150));
    await said;
    expect(l.turtle.value?.how, Turtle.slow);
    expect((b.speed, b.position), (0.7, Duration.zero));
  });

  testWidgets('the turtle right after a sentence says that one', (t) async {
    await open(t, const ReadingSettings());
    b.emitPosition(2300);
    await t.pump(const Duration(milliseconds: 10));
    await press(t);
    expect(l.turtle.value?.sentence, 's0');
    expect(b.position, Duration.zero);
  });

  testWidgets('the turtle on a paused book stops after its sentence', (
    t,
  ) async {
    await open(t, const ReadingSettings());
    b.emitPosition(500);
    await c.pause();
    await t.pump(const Duration(milliseconds: 10));
    await press(t);
    await t.pump(const Duration(milliseconds: 10));
    expect(b.playing, isTrue);
    await playTo(t, 1400);
    await playTo(t, 1980);
    await t.pump(const Duration(milliseconds: 10));
    expect((c.playing, b.speed), (false, 1));
  });

  testWidgets('going elsewhere ends the turtle', (t) async {
    await open(t, const ReadingSettings());
    b.emitPosition(1500);
    await t.pump(const Duration(milliseconds: 10));
    await press(t);
    b.emitPosition(100);
    await t.pump(const Duration(milliseconds: 10));
    await c.seekTo(3000);
    b.emitPosition(3100);
    await t.pump(const Duration(milliseconds: 10));
    expect(l.turtle.value, isNull);
    b.emitPosition(3200);
    await t.pump(const Duration(milliseconds: 10));
    expect(b.speed, 1);
  });

  testWidgets('a translation that could not be fetched is asked for again', (
    t,
  ) async {
    await open(t, const ReadingSettings(bilingual: true), sayStatus: 503);
    await c.seekTo(100);
    await playTo(t, 1900);
    await t.pump(const Duration(milliseconds: 50));
    api
      ..status = 200
      ..said.clear();
    await c.seekTo(100);
    await playTo(t, 1000);
    expect(api.said, ['Een twee.']);
  });

  testWidgets('a pause as long as the sentence counts all its parts', (
    t,
  ) async {
    await open(
      t,
      const ReadingSettings(pauseAfter: PauseAfter.length),
      text: _Split(),
    );
    await playTo(t, 3900);
    expect(b.playing, isFalse);
    await t.pump(const Duration(milliseconds: 4200)); // 4 s, and a breath
    expect(b.playing, isFalse);
    await t.pump(const Duration(milliseconds: 400));
    expect(b.playing, isTrue);
  });

  testWidgets('a second press while the turtle waits is not one more', (
    t,
  ) async {
    await open(t, const ReadingSettings());
    c.readAlong!.forgetWords();
    b.emitPosition(1500);
    final said = [l.saySlowly(), l.saySlowly()];
    await t.pump(const Duration(milliseconds: 150));
    await Future.wait(said);
    expect(l.turtle.value?.how, Turtle.slow);
  });

  testWidgets('headphones out or a call during a gap: it stays quiet', (
    t,
  ) async {
    await open(t, const ReadingSettings(pauseAfter: PauseAfter.short));
    await playTo(t, 1900);
    expect(b.playing, isFalse);
    taken.add(null);
    await t.pump(const Duration(seconds: 5));
    expect((b.playing, c.playing), (false, false));
  });

  testWidgets('the lock screen hears the real speed, and stands still in a '
      'pause', (t) async {
    await open(
      t,
      const ReadingSettings(
        paces: {'en': Pace.relaxed},
        pauseAfter: PauseAfter.short,
      ),
    );
    final h = KotobaAudioHandler()..attach(c);
    addTearDown(() => h.attach(null));
    expect(h.playbackState.value.speed, 0.9);
    await playTo(t, 1960);
    expect(b.playing, isFalse);
    expect(h.playbackState.value.speed, 0);
    expect(h.playbackState.value.playing, isTrue);
    expect(c.movingSpeed, 0, reason: 'no book time for the statistics');
    await t.pump(const Duration(milliseconds: 2100));
    expect(h.playbackState.value.speed, 0.9);
  });
}
