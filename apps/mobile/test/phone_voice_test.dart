// The phone voice: Android's own speech where there is no prepared audio,
// played through the real stream backend.
import 'dart:async';
import 'dart:io';
import 'dart:typed_data';

import 'package:flutter_test/flutter_test.dart';
import 'package:kotoba_companion/logic/prepare_estimate.dart';
import 'package:kotoba_companion/phone_speaker.dart';
import 'package:kotoba_companion/player/learning_model.dart';
import 'package:kotoba_companion/player/logic/stream_plan.dart';
import 'package:kotoba_companion/player/logic/wav.dart';
import 'package:kotoba_companion/player/phone_voice_source.dart';
import 'package:kotoba_companion/player/player_controller.dart';
import 'package:kotoba_companion/player/player_store.dart';
import 'package:kotoba_companion/player/stream_backend.dart';
import 'package:kotoba_companion/player/text_source.dart';
import 'package:kotoba_companion/protocol/book_text.dart';
import 'package:kotoba_companion/protocol/learning.dart';
import 'package:kotoba_companion/protocol/models.dart';
import 'package:kotoba_companion/protocol/stream_source.dart';
import 'package:kotoba_companion/protocol/text_models.dart';
import 'package:kotoba_companion/state/phone_voices.dart';
import 'package:kotoba_companion/state/text_library.dart';
import 'package:kotoba_companion/storage/download.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'chunk_download_test.dart' show FakeDesktop, ch;
import 'support/fake_player.dart';
import 'support/fake_speaker.dart';

/// Part [i]: three sentences of 20, 30 and 10 characters.
String textOf(int i) =>
    '${'Part $i begins so.'.padRight(19, 'x')} '
    '${'Then the second one'.padRight(29, 'y')}. '
    '${'Last one.'.padRight(9)}';

TextChunk part(int i, {bool skipped = false}) => TextChunk(
  id: 'c$i',
  index: i,
  text: textOf(i),
  sentenceIds: ['b$i:s0', 'b$i:s1', 'b$i:s2'],
  charStart: i * 100,
  charEnd: i * 100 + textOf(i).length,
  skipped: skipped,
  chapterId: 'ch${i ~/ 2}',
);

final book = BookText(
  chapters: const [
    BookChapter(id: 'ch0', title: 'One'),
    BookChapter(id: 'ch1', title: 'Two'),
  ],
  sentences: {
    for (var i = 0; i < 4; i++) ...{
      'b$i:s0': SentenceRange(i * 100, i * 100 + 19),
      'b$i:s1': SentenceRange(i * 100 + 20, i * 100 + 50),
      'b$i:s2': SentenceRange(i * 100 + 51, i * 100 + 60),
    },
  },
);

/// The audio saved on the phone and the computer's: [ready] parts play (an
/// Opus stand-in of 4 s each), others throw what being offline throws.
class Prepared implements ChunkSource, SavedChunks {
  Prepared(this.ready, {this.opens = true});
  final Set<int> ready;
  bool opens, online = false;
  final prioritized = <String>[];

  List<StreamChunk> get chunks => [
    for (var i = 0; i < 4; i++)
      StreamChunk(
        id: 'c$i',
        index: i,
        sentenceIds: part(i).sentenceIds,
        textLength: part(i).text.length,
        chapterId: part(i).chapterId,
      ),
  ];
  List<double?> get _d => [
    for (var i = 0; i < 4; i++) ready.contains(i) ? 4 : null,
  ];

  @override
  Future<StreamBook> open() async => opens || online
      ? StreamBook(chunks, _d)
      : throw StreamOffline('no computer');
  @override
  Future<List<double?>> durations() async => _d;
  @override
  Future<BookText?> bookText() async => book;
  @override
  Future<Uint8List?> chunkAudio(String id) async {
    final i = int.parse(id.substring(1));
    if (ready.contains(i)) return Uint8List.fromList([0x4f, i]);
    if (needsCard) throw WaitsForCard();
    if (online) return null;
    throw ChunkNotSaved(id);
  }

  @override
  Future<int?> nextSaved(int from) async {
    for (var i = from; i < 4; i++) {
      if (ready.contains(i)) return i;
    }
    return null;
  }

  bool needsCard = false;
  int released = 0;
  @override
  Future<void> release() async => released++;

  @override
  Future<void> prioritize(List<String> ids) async => prioritized.addAll(ids);
}

/// A longer book, nothing of it prepared.
class _Long extends Prepared {
  _Long(this.n) : super({});
  final int n;
  @override
  List<StreamChunk> get chunks => [
    for (var i = 0; i < n; i++)
      StreamChunk(
        id: 'c$i',
        index: i,
        sentenceIds: part(i).sentenceIds,
        textLength: part(i).text.length,
      ),
  ];
  @override
  Future<StreamBook> open() async => StreamBook(chunks, List.filled(n, null));
}

/// The last sentence of part 0 ends in part 1, where another one begins.
class _Split extends Prepared {
  _Split() : super({});
  static final texts = [
    TextChunk(
      id: 'c0',
      index: 0,
      text: textOf(0).substring(0, 55),
      sentenceIds: const ['b0:s0', 'b0:s1', 'b0:s2'],
      charStart: 0,
      charEnd: 55,
    ),
    TextChunk(
      id: 'c1',
      index: 1,
      text:
          '${'the rest,'.padRight(44, 'z')} ${'Another sentence'.padRight(18, 'y')}.',
      sentenceIds: const ['b0:s2', 'b1:s0'],
      charStart: 55,
      charEnd: 119,
    ),
    part(2),
  ];
  @override
  List<StreamChunk> get chunks => [
    for (final t in texts)
      StreamChunk(
        id: t.id,
        index: t.index,
        sentenceIds: t.sentenceIds,
        textLength: t.text.length,
      ),
  ];
  @override
  Future<StreamBook> open() async => StreamBook(chunks, List.filled(3, null));
  @override
  Future<List<double?>> durations() async => List.filled(3, null);
}

class _Text implements TextSource {
  _Text(this.chunks, this.source);
  final List<TextChunk> chunks;
  final PhoneVoiceSource Function() source;
  @override
  Future<List<TextChunk>> loadChunks() async => chunks;
  @override
  Future<BookText?> loadBookText() async => book;
  @override
  Future<List<ChunkWord>?> loadWords(String id) => source().words(id);
}

class Rig {
  Rig._(this.player, this.source, this.backend, this.c, this.voices);
  final FakeAudioPlayer player;
  final PhoneVoiceSource source;
  final JustAudioStreamBackend backend;
  final PlayerController c;
  final PhoneVoices voices;

  static Future<Rig> open(
    ChunkSource inner,
    FakeSpeaker speaker, {
    PhoneVoiceMode mode = PhoneVoiceMode.auto,
    String? language = 'en',
    List<TextChunk>? chunks,
    DocSummary? doc,
    bool keepPrefs = false,
  }) async {
    if (!keepPrefs) SharedPreferences.setMockInitialValues({});
    final prefs = await SharedPreferences.getInstance();
    final voices = PhoneVoices(prefs: prefs, speaker: speaker);
    await voices.setMode(mode);
    final text = chunks ?? [for (var i = 0; i < 4; i++) part(i)];
    late final PlayerController c;
    final source = PhoneVoiceSource(
      inner: inner,
      voices: voices,
      language: language,
      texts: () async => text,
      online: () => inner is Prepared && inner.online,
      onSpoken: (id, w) => c.readAlong?.setWords(id, w),
    );
    final player = FakeAudioPlayer((s) {
      // ignore: experimental_member_use
      final bytes = (s as dynamic).bytes as Uint8List;
      return wavSeconds(bytes) ?? 4;
    });
    final backend = JustAudioStreamBackend(
      source: source,
      docId: 'd1',
      player: player,
    );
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
      backend: backend,
      store: PlayerStore(prefs),
      textSource: _Text(text, () => source),
      fetchDoc: doc == null ? null : () async => doc,
    );
    await c.init();
    addTearDown(c.close);
    return Rig._(player, source, backend, c, voices);
  }

  Future<void> playOn(double seconds) async {
    // In steps, so the list is topped up on the way.
    for (var t = 0.0; t < seconds; t += 0.5) {
      player.advance(const Duration(milliseconds: 500));
      await settle();
    }
  }

  List<String> get tags => [for (final s in player.list) 'c${s.tag}'];
}

Future<void> settle() async {
  for (var i = 0; i < 30; i++) {
    await Future<void>.delayed(Duration.zero);
  }
}

Future<void> until(bool Function() ok, [String? what]) async {
  final t = Stopwatch()..start();
  while (!ok()) {
    if (t.elapsed > const Duration(seconds: 8)) fail('never: $what');
    await Future<void>.delayed(const Duration(milliseconds: 5));
  }
}

DocSummary docAt(String? sentence, [double off = 0]) => DocSummary(
  id: 'd1',
  title: 'Book',
  filename: 'b.epub',
  format: 'epub',
  status: 'ready',
  hasCover: false,
  positionSentenceId: sentence,
  positionOffsetS: off,
);

void main() {
  group('WAV', () {
    test('joins and reads back; odd and unsized data chunks', () {
      final a = Pcm(8000, 1, Uint8List.fromList([1, 0, 2, 0]));
      final wav = joinWav([a, a.silence(0.5)]);
      final r = readWav(wav);
      expect(r.frames, 2 + 4000);
      expect(r.data.sublist(0, 4), [1, 0, 2, 0]);
      // The size was never filled in.
      wav.setAll(40, [0, 0, 0, 0]);
      expect(readWav(wav).frames, 4002);
      wav.setAll(40, [255, 255, 255, 255]);
      expect(readWav(wav).frames, 4002);
    });

    test('an empty or cut file is refused', () {
      expect(() => readWav(Uint8List(0)), throwsFormatException);
      final wav = joinWav([Pcm(8000, 1, Uint8List(4))]);
      expect(() => readWav(wav.sublist(0, 44)), throwsFormatException);
      expect(() => readWav(wav.sublist(0, 20)), throwsFormatException);
    });
  });

  test('a book with only its text plays, without the skipped parts', () async {
    final speaker = FakeSpeaker();
    final r = await Rig.open(
      Prepared({}, opens: false),
      speaker,
      chunks: [part(0), part(1, skipped: true), part(2), part(3)],
    );
    expect(r.c.error, isNull);
    await until(() => r.tags.isNotEmpty, 'first part');
    await r.c.play();
    await until(() => r.tags.length == 3, 'all parts');
    expect(r.tags, ['c0', 'c1', 'c2']); // by place among the played ones
    expect(speaker.said.join(), isNot(contains('Part 1')));
    expect(r.c.phoneVoice.inUse, isTrue);
    expect(r.c.chapterTitle, 'One');
    await r.playOn(20);
    expect(r.c.playing, isFalse); // at the end (#214)
    expect(r.c.state.name, 'completed');
  });

  test('words are marked as the engine says them', () async {
    final r = await Rig.open(Prepared({}), FakeSpeaker());
    await until(() => r.c.readAlong!.wordsFor('c0') != null);
    final idx = r.c.readAlong!.index!;
    // "second" starts at character 29 of the part: 9 into its sentence, which
    // starts after the 19 characters of the first.
    final at = idx.locate(
      r.c.map,
      1900 + 950,
      words: r.c.readAlong!.wordsFor('c0'),
    )!;
    expect(at.sentence, 1);
    expect(textOf(0).substring(at.word!.start, at.word!.end), 'second');
  });

  test('without words from the engine, the sentence is marked', () async {
    final r = await Rig.open(Prepared({}), FakeSpeaker(ranges: false));
    await until(() => r.c.readAlong!.wordsFor('c0') != null);
    final words = r.c.readAlong!.wordsFor('c0');
    final idx = r.c.readAlong!.index!;
    expect(idx.locate(r.c.map, 1000, words: words)!.sentence, 0);
    final at = idx.locate(r.c.map, 1950, words: words)!;
    expect(at.sentence, 1);
    expect(at.word, isNull);
  });

  test('takes over where the saved audio ends, and stays', () async {
    final inner = Prepared({0, 3});
    final r = await Rig.open(inner, FakeSpeaker());
    await r.c.play();
    await until(() => r.tags.isNotEmpty);
    expect(r.c.phoneVoice.inUse, isFalse);
    await r.playOn(3);
    expect(r.c.phoneVoice.inUse, isFalse); // not before it runs out
    await r.playOn(1);
    await until(() => r.c.phoneVoice.inUse, 'phone voice');
    expect(r.c.streamStatus, StreamStatus.ok); // no "skipped a part"
    expect(r.c.map!.locate(r.c.positionMs)!.segment.chunkId, 'c1');
    // Part 3 is saved, but the voice does not change back by itself.
    await r.playOn(13);
    expect(r.c.map!.locate(r.c.positionMs)!.segment.chunkId, 'c3');
    expect(r.c.phoneVoice.inUse, isTrue);
    expect(await r.source.preparedAgain(1), isFalse);
    expect(await r.source.preparedAgain(3), isTrue);
  });

  test('switching back goes to the same sentence, prepared', () async {
    final inner = Prepared({}, opens: false);
    final r = await Rig.open(inner, FakeSpeaker());
    await r.c.play();
    await until(() => r.tags.length == 4);
    await r.playOn(2.5); // in the second sentence
    inner
      ..online = true
      ..ready.addAll([0, 1, 2, 3]);
    expect(await r.source.preparedAgain(0), isTrue);
    await r.c.switchVoice(phone: false);
    await until(() => r.tags.isNotEmpty);
    await settle();
    expect(r.c.phoneVoice.inUse, isFalse);
    expect(r.c.playing, isTrue);
    // The 4 s of the prepared part, at character 20 of 60.
    expect(r.c.positionMs, closeTo(4000 * 20 / textOf(0).length, 5));
  });

  test('Always reads with the phone though audio is saved', () async {
    final r = await Rig.open(
      Prepared({0, 1, 2, 3}),
      FakeSpeaker(),
      mode: PhoneVoiceMode.always,
    );
    await until(() => r.tags.isNotEmpty);
    await settle();
    expect(r.c.phoneVoice.inUse, isTrue);
  });

  test('Off leaves everything as it was', () async {
    final speaker = FakeSpeaker();
    final r = await Rig.open(Prepared({0}), speaker, mode: PhoneVoiceMode.off);
    await r.c.play();
    await until(() => r.tags.isNotEmpty);
    await r.playOn(5);
    await until(() => r.c.streamStatus == StreamStatus.notSaved);
    expect(speaker.said, isEmpty);
  });

  test('connected, the computer gets to prepare it', () async {
    final speaker = FakeSpeaker();
    final inner = Prepared({})..online = true;
    final r = await Rig.open(inner, speaker);
    await r.c.play();
    await until(() => r.c.streamStatus == StreamStatus.waiting);
    expect(speaker.said, isEmpty);
    expect(inner.prioritized, isNotEmpty);
  });

  test("a voice that needs the computer's graphics card says so", () async {
    final inner = Prepared({})
      ..online = true
      ..needsCard = true;
    final r = await Rig.open(inner, FakeSpeaker());
    await r.c.play();
    await until(() => r.c.streamStatus == StreamStatus.needsCard);
    expect(r.c.streamMessage, contains('graphics card'));
  });

  test('paused, the computer goes back to its queue: no more asking, and '
      'it is told once (#346)', () async {
    final inner = Prepared({})..online = true;
    final r = await Rig.open(inner, FakeSpeaker());
    await r.c.play();
    await until(() => inner.prioritized.isNotEmpty);
    await r.c.pause();
    await settle();
    expect(inner.released, 1);
    inner.prioritized.clear();
    // The pump keeps looking while paused; it no longer asks.
    await Future<void>.delayed(const Duration(milliseconds: 300));
    await settle();
    expect(inner.prioritized, isEmpty);
    // Played again: asked again; closed: told again.
    await r.c.play();
    await until(() => inner.prioritized.isNotEmpty);
    await r.c.close();
    await settle();
    expect(inner.released, 2);
  });

  group('the place in the book', () {
    test("the computer's sentence, not its seconds", () async {
      // 9 s into the part in the computer's voice, in its second sentence.
      final r = await Rig.open(
        Prepared({}),
        FakeSpeaker(),
        doc: docAt('b1:s1', 9),
      );
      await until(() => r.tags.isNotEmpty);
      await settle();
      expect(r.player.list.first.tag, 1);
      // The second sentence, after the 19 characters of the first.
      expect(r.player.position, const Duration(milliseconds: 1900));
    });

    test('in the rest of a split sentence reads that rest', () async {
      Future<(int, Duration)> at(double off) async {
        final r = await Rig.open(
          _Split(),
          FakeSpeaker(),
          chunks: _Split.texts,
          doc: docAt('b1:s0', off),
        );
        await until(() => r.tags.isNotEmpty);
        await settle();
        return (r.player.list.first.tag as int, r.player.position);
      }

      // Named by the sentence that begins further on in this part.
      expect(await at(1), (1, Duration.zero));
      final (tag, position) = await at(30);
      expect(tag, 1);
      expect(position, greaterThan(Duration.zero));
    });

    test('is saved as the sentence, and found again in any voice', () async {
      final r = await Rig.open(Prepared({}), FakeSpeaker());
      await r.c.play();
      await until(() => r.tags.length == 4);
      await r.playOn(2.5);
      await r.c.pause();
      await settle();
      final saved = r.c.store.position('stream-d1')!;
      expect((saved.sentenceId, saved.offsetS), ('b0:s1', 0));
      expect(r.c.snapshot!.sentenceId, 'b0:s1');
      await r.c.close();

      final again = await Rig.open(
        Prepared({0, 1, 2, 3}),
        FakeSpeaker(),
        keepPrefs: true,
      );
      expect(again.c.positionMs, closeTo(4000 * 20 / textOf(0).length, 5));
    });

    test('a seek lands on the sentence meant, in an unread part', () async {
      final speaker = FakeSpeaker()..gate = Completer();
      final r = await Rig.open(Prepared({}), speaker);
      await until(() => r.c.readAlong!.index != null);
      // Nothing is read yet: the place is a guess from the text.
      await r.c.seekTo(r.c.readAlong!.index!.seekMs(r.c.map!, 3, 2)!);
      speaker.gate!.complete();
      await until(() => r.tags.isNotEmpty);
      await settle();
      expect(r.tags.first, 'c3');
      expect(r.player.position, const Duration(milliseconds: 1900 + 3000));
    });
  });

  group('trouble', () {
    test('taps after the player was shut down do nothing (#187)', () async {
      final r = await Rig.open(Prepared({}), FakeSpeaker());
      await until(() => r.tags.isNotEmpty);
      // The backend is gone, the screen is not: its taps still come in.
      await r.backend.dispose();
      await r.backend.seek(const Duration(seconds: 3));
      await r.backend.play();
      await r.backend.pause();
      await r.backend.setSpeed(1.5);
      await r.backend.setVolume(0.5);
      await r.backend.useVoice(phone: true);
      await r.backend.dispose();
      // And through the controller, once it is closed.
      await r.c.close();
      await r.c.seekTo(2000);
      await r.c.rewind();
      await r.c.play();
      await r.c.pause();
      await r.c.setSpeed(1.2);
      await settle();
    });

    test(
      'an engine that fails halfway is restarted, the part is whole',
      () async {
        final speaker = FakeSpeaker()
          ..failures = 1
          ..failOn = 'second';
        final r = await Rig.open(Prepared({}), speaker);
        await until(() => r.tags.isNotEmpty);
        expect(speaker.resets, 1);
        // Not said twice, nothing left out.
        expect(speaker.said.take(3).join('|'), contains('second'));
        expect(speaker.said.where((s) => s.contains('Part 0')), hasLength(1));
        expect(r.source.hasSpoken('c0'), isTrue);
      },
    );

    test('one that keeps failing says so, and goes on when it can', () async {
      final speaker = FakeSpeaker()
        ..failures = 2
        ..failOn = 'second';
      final r = await Rig.open(Prepared({}), speaker);
      await r.c.play();
      await until(() => r.c.phoneVoice.problem == PhoneVoiceProblem.failed);
      expect(r.c.streamStatus, StreamStatus.phoneVoice);
      await until(() => r.tags.isNotEmpty, 'recovers');
      await settle();
      expect(r.c.phoneVoice.problem, isNull);
      expect(r.c.playing, isTrue);
    });

    test('no voice for the language: what is saved still plays', () async {
      final r = await Rig.open(
        Prepared({0, 2}),
        FakeSpeaker(),
        language: 'nl-NL',
      );
      await r.c.play();
      await until(() => r.tags.isNotEmpty);
      await r.playOn(5);
      // Goes past the gap, as before.
      await until(() => r.tags.contains('c2'));
      await r.playOn(6);
      await until(() => r.c.phoneVoice.problem != null);
      expect(r.c.phoneVoice.problem, PhoneVoiceProblem.noVoice);
      expect(
        r.c.phoneVoice.problem!.message('nl-NL'),
        'This phone has no offline voice for Dutch.',
      );
    });

    test('a voice that comes in later is found without a restart', () async {
      final speaker = FakeSpeaker();
      final r = await Rig.open(Prepared({}), speaker, language: 'nl-NL');
      await r.c.play();
      await until(
        () => r.c.phoneVoice.problem == PhoneVoiceProblem.noVoice,
        'no voice yet',
      );
      // Android was still downloading it when the user came back.
      speaker.found = const AndroidVoices(
        hasEngine: true,
        voices: [
          englishVoice,
          AndroidVoice(id: 'nl-a', language: 'nl-NL', label: 'Dutch'),
        ],
      );
      if (!r.c.playing) await r.c.play();
      await until(() => r.tags.isNotEmpty, 'reads');
      expect(speaker.voiceIds, {'nl-a'});
      expect(r.c.phoneVoice.problem, isNull);
    });

    test('no engine', () async {
      final r = await Rig.open(
        Prepared({}),
        FakeSpeaker(found: AndroidVoices.none),
      );
      await until(() => r.c.phoneVoice.problem == PhoneVoiceProblem.noEngine);
    });

    test('moving away while a part is being spoken', () async {
      final speaker = FakeSpeaker()..gate = Completer();
      final r = await Rig.open(Prepared({}), speaker);
      await settle();
      await r.c.seekTo(r.c.map!.segments[2].startMs);
      speaker.gate!.complete();
      await until(() => r.tags.isNotEmpty);
      expect(r.tags.first, 'c2');
      expect(
        speaker.said.where((s) => s.contains('Part 0')).length,
        lessThan(2),
      );
    });
  });

  test(
    'a sleep timer for the end of the chapter follows the chapter',
    () async {
      final r = await Rig.open(Prepared({}), FakeSpeaker());
      final guess = r.c.map!.chapters[0].endMs;
      r.c.setSleepEndOfChapter();
      expect(r.c.sleep.chapterEndMs, guess);
      await until(() => r.tags.length == 4);
      await settle();
      expect(r.c.map!.chapters[0].endMs, isNot(guess)); // now measured
      expect(r.c.sleep.chapterEndMs, r.c.map!.chapters[0].endMs);
      r.c.cancelSleep();
    },
  );

  test('audio that was played is let go of', () async {
    final r = await Rig.open(
      _Long(40),
      FakeSpeaker(),
      mode: PhoneVoiceMode.always,
      chunks: [for (var i = 0; i < 40; i++) part(i)],
    );
    await r.c.play();
    await until(() => r.player.list.isNotEmpty, 'sound');
    await r.playOn(150);
    expect(r.player.given.length, greaterThan(20));
    int size(Object s) => ((s as dynamic).bytes as Uint8List).length;
    expect(r.player.given.where((s) => size(s) > 0).length, lessThan(16));
    expect(r.player.list.every((s) => size(s) > 0), isTrue);
    // Going back speaks it again.
    await r.c.seekTo(0);
    await until(() => r.tags.first == 'c0', 'the start');
    expect(r.player.list.every((s) => size(s) > 0), isTrue);
    expect(r.player.given.where((s) => size(s) > 0).length, lessThan(16));
  });

  test("the engine's word places, in the order Android 15 gives them", () {
    // Measured: "It was a bright cold day in April." written to a file.
    final r = spokenRanges([360, 0, 2, 2520, 3, 6, 6240, 7, 8], 34);
    expect(r, [
      (start: 0, end: 2, frame: 360),
      (start: 3, end: 6, frame: 2520),
      (start: 7, end: 8, frame: 6240),
    ]);
    // As documented.
    expect(spokenRanges([0, 2, 360, 3, 6, 2520, 7, 8, 6240], 34), r);
    expect(spokenRanges([], 34), isEmpty);
    expect(spokenRanges([50, 60, 70], 34), isEmpty);
  });

  group('voices', () {
    test('those that need a connection are never offered', () {
      final v = AndroidVoices.fromChannel({
        'engine': 'com.google.android.tts',
        'default': 'cloud',
        'voices': [
          {'id': 'cloud', 'language': 'en-US', 'network': true},
          {'id': 'local', 'language': 'en-US', 'network': false},
          {
            'id': 'missing',
            'language': 'en-US',
            'network': false,
            'installed': false,
          },
          {'id': 'unknown', 'language': 'en-US'},
        ],
      });
      expect(v.voices.map((x) => x.id), ['local']);
      expect(v.defaultId, isNull);
      expect(AndroidVoices.fromChannel({'engine': null}).hasEngine, isFalse);
    });

    test('a choice is kept for each language', () async {
      SharedPreferences.setMockInitialValues({});
      final prefs = await SharedPreferences.getInstance();
      final v = PhoneVoices(
        prefs: prefs,
        speaker: FakeSpeaker(
          found: const AndroidVoices(
            hasEngine: true,
            voices: [
              englishVoice,
              otherEnglishVoice,
              AndroidVoice(id: 'nl', language: 'nl-NL', label: 'Nederlands'),
            ],
          ),
        ),
      );
      await v.load();
      expect(v.mode, PhoneVoiceMode.auto); // the default
      await v.setVoice('en', 'en-b');
      expect(v.voiceFor('en-GB')!.id, 'en-b');
      expect(v.voiceFor('nl')!.id, 'nl');
      expect(v.voiceFor('de'), isNull);
      expect(v.nameOf(otherEnglishVoice), 'English (United States), voice 2');
    });

    test(
      'a tag that names no language is read by the chosen voice (#188)',
      () async {
        SharedPreferences.setMockInitialValues({});
        final prefs = await SharedPreferences.getInstance();
        final v = PhoneVoices(
          prefs: prefs,
          speaker: FakeSpeaker(
            found: const AndroidVoices(
              hasEngine: true,
              voices: [
                englishVoice,
                otherEnglishVoice,
                AndroidVoice(id: 'fil', language: 'fil-PH', label: 'Filipino'),
              ],
            ),
          ),
        );
        await v.load();
        await v.setVoice(null, 'en-b');
        for (final tag in ['und', 'mul', 'zxx', 'xx', 'qaa', 'English', '']) {
          expect(v.problemFor(tag), isNull, reason: tag);
          expect(v.voiceFor(tag)!.id, 'en-b', reason: tag);
          expect(v.voicesFor(tag), hasLength(3), reason: tag);
        }
        // Real languages still need their own voice.
        expect(v.problemFor('ar'), PhoneVoiceProblem.noVoice);
        expect(v.problemFor('ara'), PhoneVoiceProblem.noVoice);
        // Three-letter codes are languages too; and one a voice has counts.
        expect(v.voiceFor('eng')!.language, startsWith('en'));
        expect(v.voiceFor('fil')!.id, 'fil');
        expect(
          PhoneVoiceProblem.noVoice.message('und'),
          'This phone has no offline voice.',
        );
        expect(
          PhoneVoiceProblem.noVoice.message('ara'),
          'This phone has no offline voice for Arabic.',
        );
      },
    );

    test('spokenLanguage', () {
      expect(spokenLanguage('en-GB'), 'en-GB');
      expect(spokenLanguage('eng_US'), 'en-US');
      expect(spokenLanguage('NL'), 'nl');
      expect(spokenLanguage('iw'), 'iw');
      for (final t in [
        null,
        '',
        'und',
        'mul',
        'zxx',
        'mis',
        'xx',
        'q',
        'English',
      ]) {
        expect(spokenLanguage(t), isNull, reason: t);
      }
    });
  });

  test('very long sentences are cut at spaces; symbols are not spoken', () {
    final long = 'word ' * 1500;
    final cut = speakable(long, 0, long.length);
    expect(cut.length, 3);
    expect(cut.every((p) => p.$2 - p.$1 <= maxSpokenChars), isTrue);
    expect(cut.map((p) => long.substring(p.$1, p.$2)).join(), long);
    expect(speakable('* * *', 0, 5), isEmpty);
  });

  group('the text of the library', () {
    late Directory tmp;
    setUp(() => tmp = Directory.systemTemp.createTempSync('kotoba-text'));
    tearDown(() => tmp.deleteSync(recursive: true));

    DocSummary doc(
      String id, {
      int v = 1,
      String skips = '',
      String st = 'ready',
    }) => DocSummary.fromJson({
      'id': id,
      'title': id,
      'status': st,
      'language': 'en',
      'text_version': v,
      'skips': skips,
    });

    test('comes once for every book, again when it changes', () async {
      final d = _Counting([ch(0)]);
      final lib = TextLibrary(baseDir: tmp, api: () => d);
      await lib.sync([doc('a'), doc('b'), doc('c', st: 'extracting')]);
      expect(d.asked, ['a', 'b']);
      expect(lib.has('c'), isFalse);
      await lib.sync([doc('a'), doc('b')]);
      expect(d.asked, ['a', 'b']);
      await lib.sync([doc('a', v: 2), doc('b', skips: 'skip_tables')]);
      expect(d.asked, ['a', 'b', 'a', 'b']);
      // Still known after a restart, with nothing in reach.
      final later = TextLibrary(baseDir: tmp, api: () => null);
      expect(later.has('a'), isTrue);
      expect(later.languages, ['en']);
      expect(await readTextSidecar(later.chunksPath('a')), isNotEmpty);
      // Gone from the computer: gone here.
      await later.sync([doc('b', skips: 'skip_tables')]);
      expect(later.has('a'), isFalse);
      expect(Directory('${tmp.path}/texts/a').existsSync(), isFalse);
    });

    test(
      'learning turned on later is known offline, with its translation',
      () async {
        DocSummary learn(bool on, {int v = 1}) =>
            DocSummary.fromJson({...doc('a', v: v).toJson(), 'learning': on});
        final d = _Counting([ch(0)])
          ..reference = const ReferenceText(
            language: 'nl',
            machine: false,
            matches: [
              (sentences: ['b0:s0'], text: 'Een.'),
            ],
          );
        final lib = TextLibrary(baseDir: tmp, api: () => d);
        final file = File(learningSidecarPath(lib.chunksPath('a')));
        await lib.sync([learn(false)]);
        expect(file.existsSync(), isFalse);
        await lib.sync([learn(true)]);
        expect(d.asked, ['a'], reason: 'the text itself is still right');
        final later = TextLibrary(baseDir: tmp, api: () => null);
        expect(later.doc('a')!.learning, isTrue);
        expect(file.existsSync(), isTrue);
        // Another text: the old translation's sentences are not in it.
        d.reference = null;
        await lib.sync([learn(true, v: 2)]);
        expect(file.existsSync(), isFalse);
      },
    );
    test('the Library\'s books come first, and stay when the computer '
        'drops them (#344)', () async {
      final d = _Counting([ch(0)]);
      final lib = TextLibrary(baseDir: tmp, api: () => d);
      bool kept(String id) => id == 'c';
      await lib.sync([doc('a'), doc('b'), doc('c')], keep: kept);
      expect(d.asked, ['c', 'a', 'b']);
      await lib.sync([doc('a')], keep: kept);
      expect((lib.has('a'), lib.has('b'), lib.has('c')), (true, false, true));
      // One book sent: its text at once.
      await lib.fetch(doc('d'));
      expect(lib.has('d'), isTrue);
    });

    test('what a lost connection leaves comes the next time', () async {
      final d = _Counting([ch(0)])..failFrom = 1;
      final lib = TextLibrary(baseDir: tmp, api: () => d);
      await lib.sync([doc('a'), doc('b'), doc('c')]);
      expect((lib.has('a'), lib.has('b'), lib.has('c')), (true, false, false));
      d.failFrom = null;
      await lib.sync([doc('a'), doc('b'), doc('c')]);
      expect(lib.has('b') && lib.has('c'), isTrue);
    });

    test("the computer's skip settings are part of what a copy is of", () {
      final d = DocSummary.fromJson({
        'id': 'a',
        'skip_tables': true,
        'skip_captions': false,
        'skip_front_matter': true,
      });
      expect(d.skips, 'skip_front_matter,skip_tables');
      expect(DocSummary.fromJson(d.toJson()).skips, d.skips);
    });
  });
}

class _Counting extends FakeDesktop {
  _Counting(super.chunks);
  final asked = <String>[];
  int? failFrom;
  @override
  Future<List<TextChunk>> getTextChunks(String docId) async {
    if (failFrom != null && asked.length >= failFrom!) {
      throw const SocketException('gone');
    }
    asked.add(docId);
    return [part(0)];
  }

  @override
  Future<BookText> getBookText(String docId) async => book;
}
