// Language learning in the player: the translation under the text, looking
// up a tapped word, the word list (#325).
import 'dart:async';
import 'dart:io';
import 'dart:typed_data';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:kotoba_companion/app.dart';
import 'package:kotoba_companion/player/learner_listening.dart';
import 'package:kotoba_companion/player/learning_model.dart';
import 'package:kotoba_companion/player/logic/left_off.dart';
import 'package:kotoba_companion/player/player_controller.dart';
import 'package:kotoba_companion/player/player_screen.dart';
import 'package:kotoba_companion/player/player_store.dart';
import 'package:kotoba_companion/player/read_along_view.dart';
import 'package:kotoba_companion/player/text_source.dart';
import 'package:kotoba_companion/protocol/book_text.dart';
import 'package:kotoba_companion/protocol/kotoba_api.dart';
import 'package:kotoba_companion/protocol/learning.dart';
import 'package:kotoba_companion/protocol/models.dart';
import 'package:kotoba_companion/protocol/text_models.dart';
import 'package:kotoba_companion/screens/words_screen.dart';
import 'package:kotoba_companion/state/app_state.dart';
import 'package:kotoba_companion/state/reading_settings.dart';
import 'package:kotoba_companion/storage/download.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'player_test.dart' show FakeBackend;
import 'widget_test.dart' show makeDeps;

const _text = 'El perro corre. La casa es grande.';

class _Text implements TextSource {
  @override
  Future<List<TextChunk>> loadChunks() async => const [
    TextChunk(
      id: 'c0',
      index: 0,
      text: _text,
      sentenceIds: ['s0', 's1'],
      chapterId: 'ch',
      charStart: 100,
      charEnd: 100 + _text.length,
    ),
  ];
  @override
  Future<List<ChunkWord>?> loadWords(String chunkId) async => null;
  @override
  Future<BookText?> loadBookText() async => BookText.fromTextJson({
    'chapters': [
      {
        'id': 'ch',
        'title': 'One',
        'block_ids': ['b'],
      },
    ],
    'blocks': [
      {
        'id': 'b',
        'kind': 'paragraph',
        'text': _text,
        'char_start': 100,
        'char_end': 100 + _text.length,
        'sentences': [
          {'id': 's0', 'char_start': 100, 'char_end': 115},
          {'id': 's1', 'char_start': 116, 'char_end': 100 + _text.length},
        ],
      },
    ],
  });
}

/// The first sentence goes on in the second part, "La casa" in both.
class _TwoParts implements TextSource {
  static const one = 'La casa blanca del pueblo,', two = 'la casa de Ana.';
  @override
  Future<List<TextChunk>> loadChunks() async => const [
    TextChunk(
      id: 'c0',
      index: 0,
      text: one,
      sentenceIds: ['s0'],
      chapterId: 'ch',
      charStart: 0,
      charEnd: one.length,
    ),
    TextChunk(
      id: 'c1',
      index: 1,
      text: two,
      sentenceIds: ['s0'],
      chapterId: 'ch',
      charStart: one.length + 1,
      charEnd: one.length + 1 + two.length,
    ),
  ];
  @override
  Future<List<ChunkWord>?> loadWords(String chunkId) async => null;
  @override
  Future<BookText?> loadBookText() async => BookText.fromTextJson({
    'chapters': <Object>[],
    'blocks': [
      {
        'id': 'b',
        'kind': 'paragraph',
        'text': '$one $two',
        'char_start': 0,
        'char_end': one.length + 1 + two.length,
        'sentences': [
          {
            'id': 's0',
            'char_start': 0,
            'char_end': one.length + 1 + two.length,
          },
        ],
      },
    ],
  });
}

/// Sixty parts of a second each.
class _Long implements TextSource {
  static String _part(int i) => 'Parte $i.'.padRight(12, '.');
  @override
  Future<List<TextChunk>> loadChunks() async => [
    for (var i = 0; i < 60; i++)
      TextChunk(
        id: 'c$i',
        index: i,
        text: _part(i),
        sentenceIds: ['s$i'],
        chapterId: 'ch',
        charStart: i * 13,
        charEnd: i * 13 + 12,
      ),
  ];
  @override
  Future<List<ChunkWord>?> loadWords(String chunkId) async => null;
  @override
  Future<BookText?> loadBookText() async => null;
}

class _Api extends Fake implements KotobaApi {
  /// Holds the words of a chapter back.
  Completer<void>? wordsGate;
  final lookedUp = <(String, String, String)>[];
  Map<String, List<WordToken>>? tokens;
  List<DictionaryEntry> phrases = const [];
  final put = <(String, String, Map<String, Object?>)>[];
  ReferenceText? reference = const ReferenceText(
    language: 'en',
    machine: false,
    matches: [
      (sentences: ['s0'], text: 'The dog runs.'),
      (sentences: ['s1'], text: 'The house is big.'),
    ],
  );
  List<SavedWord> words = const [
    SavedWord(
      language: 'es',
      lemma: 'casa',
      known: false,
      definition: 'house',
      sentence: 'La casa es grande.',
    ),
  ];

  @override
  void close({bool force = true}) {}
  int referencesRead = 0;
  @override
  Future<ReferenceText?> getReferenceText(String docId) async {
    referencesRead++;
    return reference;
  }

  /// The status the words are refused with, if they are.
  int? wordsRefused;
  @override
  Future<Map<String, List<WordToken>>> chapterWords(String d, String c) async {
    if (wordsRefused case final status?) throw ApiException(status, '');
    await wordsGate?.future;
    return tokens ??
        {
          's1': const [
            WordToken(0, 2, 'el', null),
            WordToken(3, 7, 'casa', null),
            WordToken(8, 10, 'ser', null),
            WordToken(11, 17, 'grande', null),
          ],
        };
  }

  @override
  Future<WordLookup> lookUp(
    String l,
    String word,
    String lemma, {
    String? reading,
    String before = '',
    String after = '',
  }) async {
    lookedUp.add((before, word, after));
    return found ??
        WordLookup(
          phrases: phrases,
          entries: [
            DictionaryEntry(lemma, null, 'noun', const ['house', 'home']),
          ],
          parts: const [],
          dictionaryInstalled: true,
        );
  }

  WordLookup? found;
  DictionaryChoice? dictionary;
  DictionaryProgress? getting;
  @override
  Future<DictionaryChoice?> dictionaryFor(String language) async {
    whenAsked?.call();
    return dictionary;
  }

  void Function()? whenAsked;
  @override
  Future<DictionaryProgress?> dictionaryProgress(String l, String r) async =>
      getting;
  @override
  Future<void> installDictionary(String learning, String reading) async =>
      getting = (installed: false, percent: 40, error: null);

  SaidHere? here;
  final asked = <(String, String, String, String)>[];
  @override
  Future<SaidHere?> findInTranslation({
    required String before,
    required String word,
    required String after,
    required String language,
    required String translation,
    required String translationLanguage,
    required List<String> meanings,
    required String meaningsLanguage,
  }) async {
    asked.add((before, word, after, translation));
    return here;
  }

  @override
  Future<void> putWord(String l, String lemma, Map<String, Object?> b) async {
    put.add((l, lemma, b));
    if (b['saved'] == false) words = const [];
  }

  @override
  Future<List<SavedWord>> savedWords() async => words;

  final said = <String>[];
  @override
  Future<Uint8List> say(String language, String text, {String? docId}) async {
    said.add(text);
    throw ApiException(409, 'no voice');
  }
}

class _App extends AppState {
  _App(AppState base, this._api)
    : super(
        desktopStore: base.desktopStore,
        credentialStore: base.credentialStore,
      );
  final _Api _api;
  bool online = true;
  @override
  bool get isConnected => online;
  @override
  KotobaApi? get api => _api;
}

void main() {
  late _Api api;
  late ReadingPrefs prefs;
  late PlayerController player;
  late FakeBackend backend;

  Future<void> open(
    WidgetTester t, {
    bool learning = true,
    bool began = true,
    TextSource? text,
    Widget Function(PlayerController c)? show,
    _Api? with_,
    Future<DocSummary?> Function()? fetchDoc,
  }) async {
    final base = await makeDeps(ConnStatus.connected);
    api = with_ ?? _Api();
    prefs = ReadingPrefs(await SharedPreferences.getInstance());
    backend = FakeBackend()..duration = const Duration(minutes: 1);
    late final PlayerController c;
    final model = LearningModel(
      docId: 'd1',
      api: () => api,
      language: () =>
          (fetchDoc == null ? learning : c.knownDoc?.learning ?? false)
          ? 'es'
          : null,
    );
    if (began) model.begin();
    c = PlayerController(
      fetchDoc: fetchDoc,
      download: Download(
        exportId: 'e1',
        docId: 'd1',
        docTitle: 'Libro',
        format: 'm4b',
        filename: 'm.m4b',
        path: '/nonexistent/m.m4b',
        sizeBytes: 1,
        downloadedAt: DateTime(2026),
      ),
      backend: backend,
      store: PlayerStore(await SharedPreferences.getInstance()),
      timeline: Timeline(
        exportId: 'e1',
        docId: 'd1',
        durationMs: 60000,
        chapters: const [],
        segments: text == null
            ? const [TimelineSegment('c0', 's0', 0, 60000)]
            : text is _Long
            ? [
                for (var i = 0; i < 60; i++)
                  TimelineSegment('c$i', 's$i', i * 1000, (i + 1) * 1000),
              ]
            : const [
                TimelineSegment('c0', 's0', 0, 30000),
                TimelineSegment('c1', 's0', 30000, 60000),
              ],
      ),
      textSource: text ?? _Text(),
      learning: model,
      listening: show == null
          ? null
          : LearnerListening(learning: model, settings: () => prefs.reading),
    );
    addTearDown(c.close);
    player = c;
    await c.init();
    await t.pumpWidget(
      Deps(
        app: base.app,
        downloads: base.downloads,
        uploads: base.uploads,
        tracker: base.tracker,
        reading: prefs,
        child: MaterialApp(
          home: show?.call(c) ?? Scaffold(body: ReadAlongView(controller: c)),
        ),
      ),
    );
    await t.pumpAndSettle();
  }

  /// Taps the middle of [word] in the book's text.
  Future<void> tapWord(
    WidgetTester t,
    String word, {
    String text = _text,
    bool settle = true,
  }) async {
    final f = find.textContaining(text.substring(0, 8), findRichText: true);
    final range = f.evaluate().isEmpty
        ? throw StateError('no text')
        : t.getRect(f.first);
    final p = TextPainter(
      text: t.widget<RichText>(f.first).text,
      textDirection: TextDirection.ltr,
      textScaler: t.widget<RichText>(f.first).textScaler,
    )..layout(maxWidth: range.width);
    final at = text.indexOf(word);
    final box = p
        .getBoxesForSelection(
          TextSelection(baseOffset: at, extentOffset: at + word.length),
        )
        .first
        .toRect();
    await t.tapAt(range.topLeft + box.center);
    settle ? await t.pumpAndSettle() : await t.pump();
  }

  testWidgets('the translation stands under the text, until switched off', (
    t,
  ) async {
    await open(t);
    expect(find.text('The dog runs. The house is big.'), findsOneWidget);
    TextDirection? direction(String text) =>
        t.widget<Text>(find.text(text)).textDirection;
    expect(direction('The dog runs. The house is big.'), TextDirection.ltr);
    // A translation has the direction of its own language.
    api.reference = const ReferenceText(
      language: 'ar',
      machine: false,
      matches: [
        (sentences: ['s0'], text: 'يركض الكلب.'),
      ],
    );
    await player.learning!.load();
    await t.pumpAndSettle();
    expect(direction('يركض الكلب.'), TextDirection.rtl);
    prefs.reading = prefs.reading.copyWith(translation: false);
    await t.pumpAndSettle();
    expect(find.text('يركض الكلب.'), findsNothing);
    expect(find.textContaining('The dog runs.'), findsNothing);
  });

  testWidgets('without a dictionary the sheet gets one, then says what the '
      'word means', (t) async {
    await open(t);
    api
      ..found = const WordLookup(entries: [], parts: [])
      ..dictionary = const DictionaryChoice(
        language: 'en',
        installed: false,
        name: 'Wiktionary',
        sizeMb: 103,
      );
    await tapWord(t, 'casa');
    await t.pump();
    // Without being asked: a word was tapped to know what it means.
    expect(find.text('Getting the dictionary 40%'), findsOneWidget);
    api
      ..found = null
      ..getting = null
      ..dictionary = const DictionaryChoice(
        language: 'en',
        installed: true,
        name: 'Wiktionary',
      );
    await t.pump(const Duration(seconds: 2));
    await t.pumpAndSettle();
    expect(find.textContaining('house, home'), findsOneWidget);
    expect(find.byKey(const Key('get-dictionary')), findsNothing);
  });

  testWidgets('the words of the book are cut anew with a new dictionary, which '
      'can be there just as the sheet opens', (t) async {
    await open(t);
    api
      ..found = const WordLookup(entries: [], parts: [])
      ..dictionary = const DictionaryChoice(
        language: 'en',
        installed: true,
        name: 'Wiktionary',
      );
    final show = tapWord(t, 'casa', settle: false);
    api.whenAsked = () => api.found = null;
    await show;
    await t.pumpAndSettle();
    expect(find.textContaining('house, home'), findsOneWidget);
    await t.tapAt(const Offset(10, 10));
    await t.pumpAndSettle();
    api.tokens = {
      's1': const [WordToken(3, 17, 'casa grande', null)],
    };
    await tapWord(t, 'grande');
    expect(api.lookedUp.last.$2, 'casa es grande');
  });

  testWidgets('the first tap starts reading there, the next looks a word up', (
    t,
  ) async {
    await open(t, began: false);
    expect(find.byKey(const Key('start-hint')), findsOneWidget);
    player.choice = const PositionChoice(
      phoneMs: 1000,
      desktopMs: 50000,
      desktopNewer: true,
      atDesktop: false,
    );
    await tapWord(t, 'casa');
    expect(player.choice, isNull); // a third place was picked
    expect(find.byKey(const Key('word-sheet')), findsNothing);
    expect(player.positionMs, greaterThan(20000));
    expect(player.playing, isTrue);
    expect(find.byKey(const Key('start-hint')), findsNothing);
    await tapWord(t, 'casa');
    expect(find.byKey(const Key('word-sheet')), findsOneWidget);
    // Paused for the word; reading from there reads.
    expect(player.playing, isFalse);
    await t.tap(find.byKey(const Key('word-read-from-here')));
    await t.pumpAndSettle();
    expect(player.playing, isTrue);
  });

  testWidgets('who only wants to read can look words up at once', (t) async {
    await open(t, began: false);
    await t.tap(find.byKey(const Key('look-up-instead')));
    await t.pumpAndSettle();
    await tapWord(t, 'casa');
    expect(find.byKey(const Key('word-sheet')), findsOneWidget);
  });

  testWidgets('a book that is played already needs no first tap', (t) async {
    await open(t, began: false);
    await player.play();
    await t.pumpAndSettle();
    expect(find.byKey(const Key('start-hint')), findsNothing);
  });

  testWidgets('a tapped word is looked up and saved with its sentence', (
    t,
  ) async {
    await open(t);
    await tapWord(t, 'casa');
    expect(find.byKey(const Key('word-sheet')), findsOneWidget);
    expect(find.textContaining('house, home'), findsOneWidget);
    await t.tap(find.byKey(const Key('word-all-meanings')));
    await t.pumpAndSettle();
    expect(find.text('2. home'), findsOneWidget);
    await t.tap(find.byKey(const Key('word-save')));
    await t.pumpAndSettle();
    final (language, lemma, body) = api.put.single;
    expect((language, lemma), ('es', 'casa'));
    expect(body['sentence'], 'La casa es grande.');
    expect(body['reference'], 'The house is big.');
    expect(body['definition'], 'house, home');
    await t.tap(find.byKey(const Key('word-known')));
    await t.pumpAndSettle();
    expect(api.put.last.$3, {'status': 'known'});
    // Reading from there is still one tap away.
    await t.tap(find.byKey(const Key('word-read-from-here')));
    await t.pumpAndSettle();
    expect(find.byKey(const Key('word-sheet')), findsNothing);
    expect(player.positionMs, greaterThan(20000));
  });

  testWidgets('the word that says it here, and that meaning first', (t) async {
    await open(t);
    api.here = const SaidHere(
      before: 'The ',
      word: 'home',
      after: ' is big.',
      sure: false,
      meaning: 1,
    );
    await tapWord(t, 'casa');
    expect(api.asked.single, (
      'La ',
      'casa',
      ' es grande.',
      'The house is big.',
    ));
    expect(find.textContaining('home, house'), findsOneWidget);
    await t.tap(find.byKey(const Key('word-all-meanings')));
    await t.pumpAndSettle();
    expect(find.text('1. home · here'), findsOneWidget);
    expect(find.text('2. house'), findsOneWidget);
    await t.tap(find.byKey(const Key('word-save')));
    await t.pumpAndSettle();
    expect(api.put.single.$3['definition'], 'home, house');
  });

  test('a long translation is cut at words around the one it is about', () {
    expect(clipAround('The ', ' is big.', 220), ('The ', ' is big.'));
    final (before, after) = clipAround('before ' * 50, ' after' * 50, 220);
    expect(before, matches(RegExp(r'^…(before )+$')));
    expect(after, matches(RegExp(r'^( after)+…$')));
    expect(before.length + after.length, lessThan(225));
    expect(clipAround('', ' after' * 50, 220).$2.length, greaterThan(200));
  });

  test('names and other words get no line of their own', () {
    DictionaryEntry e(String word, String kind) =>
        DictionaryEntry(word, null, kind, const ['x']);
    final all = [
      e('historia', 'noun'),
      e('historiar', 'verb'),
      e('historia', 'adjective'),
      e('historia', 'name'),
    ];
    kinds(String surface) => [
      for (final e in DictionaryEntry.worthALine(all, surface)) e.kind,
    ];
    expect(kinds('Historia'), ['noun', 'adjective']);
    expect(kinds('historie'), ['noun', 'verb', 'adjective']);
  });

  testWidgets('a saying the word is part of comes first', (t) async {
    await open(t);
    api.phrases = const [
      DictionaryEntry('casa grande', null, null, ['manor']),
    ];
    await tapWord(t, 'casa');
    expect(find.text('Here it is part of'), findsOneWidget);
    expect(
      t.getTopLeft(find.text('manor')).dy,
      lessThan(t.getTopLeft(find.textContaining('house, home')).dy),
    );
  });

  testWidgets('in another language, or switched off, a tap reads from there', (
    t,
  ) async {
    await open(t, learning: false);
    await tapWord(t, 'casa');
    expect(find.byKey(const Key('word-sheet')), findsNothing);
    expect(player.positionMs, greaterThan(20000));

    await open(t);
    prefs.reading = prefs.reading.copyWith(tapWords: false);
    await t.pumpAndSettle();
    await tapWord(t, 'casa');
    expect(find.byKey(const Key('word-sheet')), findsNothing);
    expect(player.positionMs, greaterThan(20000));
  });

  const parts = {
    's0': [
      WordToken(3, 7, 'casa', null),
      WordToken(8, 14, 'blanco', null),
      WordToken(30, 34, 'casa', null),
    ],
  };

  testWidgets('a word is looked up and saved with its whole sentence, also '
      'one that goes on in the next part', (t) async {
    await open(t, text: _TwoParts(), with_: _Api()..tokens = parts);
    await tapWord(t, 'casa', text: _TwoParts.two);
    // What stands before it tells a name from a verb, also in Spanish.
    final before = '${_TwoParts.one} la ';
    expect(api.lookedUp.single, (
      before.substring(before.length - 20),
      'casa',
      ' de Ana.',
    ));
    await t.tap(find.byKey(const Key('word-save')));
    await t.pumpAndSettle();
    expect(api.put.single.$3['sentence'], '${_TwoParts.one} ${_TwoParts.two}');
  });

  testWidgets('taps while the words are on their way open one sheet, and a '
      'late answer does not move the book', (t) async {
    final gate = Completer<void>();
    await open(t, with_: _Api()..wordsGate = gate);
    await tapWord(t, 'casa', settle: false);
    await tapWord(t, 'grande', settle: false);
    gate.complete();
    await t.pumpAndSettle();
    expect(find.byKey(const Key('word-sheet')), findsOneWidget);
    expect(api.lookedUp.single.$2, 'grande');
  });

  testWidgets('says so when words cannot be looked up, and tries again', (
    t,
  ) async {
    await open(t, with_: _Api()..wordsRefused = 500);
    await tapWord(t, 'casa', settle: false);
    await t.pump();
    expect(find.text("Words can't be looked up right now"), findsOneWidget);
    expect(find.byKey(const Key('word-sheet')), findsNothing);
    expect(backend.playing, isFalse, reason: 'the book does not jump there');
    api.wordsRefused = null;
    await tapWord(t, 'casa');
    expect(find.byKey(const Key('word-sheet')), findsOneWidget);
  });

  testWidgets('the book is quiet while a word is open, then goes on', (
    t,
  ) async {
    await open(t);
    await player.play();
    await t.pump();
    await tapWord(t, 'casa');
    expect(backend.playing, isFalse);
    await t.tapAt(const Offset(10, 10));
    await t.pumpAndSettle();
    expect(find.byKey(const Key('word-sheet')), findsNothing);
    expect(backend.playing, isTrue);
    await player.pause();
    await tapWord(t, 'casa');
    await t.tapAt(const Offset(10, 10));
    await t.pumpAndSettle();
    expect(backend.playing, isFalse, reason: 'it was not playing');
  });

  testWidgets('a word that is not in the dictionary: its parts as parts', (
    t,
  ) async {
    final a = _Api()
      ..found = const WordLookup(
        entries: [],
        parts: [
          DictionaryEntry('ca', 'kah', null, ['first half'], ipa: '/ka/'),
          DictionaryEntry('sa', null, null, ['second half']),
        ],
        dictionaryInstalled: true,
      );
    await open(t, with_: a);
    await tapWord(t, 'casa');
    expect(find.textContaining('Its parts'), findsOneWidget);
    expect(find.text('Meanings'), findsNothing);
    expect(find.textContaining('casa  kah', findRichText: true), findsNothing);
    expect(find.textContaining('/ka/', findRichText: true), findsNothing);
  });

  for (final (width, scale) in [(320.0, 1.0), (360.0, 1.0), (360.0, 1.5)]) {
    testWidgets('fits a phone $width wide, text x$scale', (t) async {
      t.view.physicalSize = Size(width, 700);
      t.view.devicePixelRatio = 1;
      t.platformDispatcher.textScaleFactorTestValue = scale;
      addTearDown(t.view.reset);
      addTearDown(t.platformDispatcher.clearAllTestValues);
      await open(t, show: (c) => PlayerScreen(controller: c));
      expect(find.byKey(const Key('turtle')), findsOneWidget);
      expect(t.takeException(), isNull, reason: 'the short controls');
      await t.tap(find.byKey(const Key('more-controls')));
      await t.pumpAndSettle();
      expect(t.takeException(), isNull, reason: 'all controls');
      final play = t.getCenter(find.byKey(const Key('play-pause')));
      expect(play.dx, closeTo(width / 2, 1));
      await t.tap(find.byKey(const Key('fewer-controls')));
      await t.pumpAndSettle();
      await tapWord(t, 'casa');
      expect(find.byKey(const Key('word-sheet')), findsOneWidget);
      expect(t.takeException(), isNull, reason: 'the word');
    });
  }

  testWidgets('a translation that comes in late leaves the text in place', (
    t,
  ) async {
    await open(t, text: _Long(), with_: _Api()..reference = null);
    await player.seekTo(30500);
    await t.pumpAndSettle();
    final now = find.textContaining('Parte 30.', findRichText: true);
    final at = t.getTopLeft(now).dy;
    api.reference = ReferenceText(
      language: 'en',
      machine: false,
      matches: [
        for (var i = 0; i < 60; i++)
          (sentences: ['s$i'], text: 'Part $i, which is longer. ' * 6),
      ],
    );
    await player.learning!.load();
    await t.pumpAndSettle();
    expect(t.getTopLeft(now).dy, closeTo(at, 30));
  });

  testWidgets("the phone's own text size changed: still at the sentence", (
    t,
  ) async {
    addTearDown(t.platformDispatcher.clearTextScaleFactorTestValue);
    await open(t, text: _Long(), with_: _Api()..reference = null);
    await player.seekTo(30500);
    await t.pumpAndSettle();
    final now = find.textContaining('Parte 30.', findRichText: true);
    final at = t.getTopLeft(now).dy;
    t.platformDispatcher.textScaleFactorTestValue = 2;
    await t.pumpAndSettle();
    expect(t.getTopLeft(now).dy, closeTo(at, 60));
  });

  test('the translation is kept next to a saved text only', () async {
    final tmp = Directory.systemTemp.createTempSync('learning');
    addTearDown(() => tmp.deleteSync(recursive: true));
    final path = '${tmp.path}/chunks.json';
    LearningModel model(_Api? a) => LearningModel(
      docId: 'd1',
      api: () => a,
      language: () => 'es',
      textPath: path,
    );
    final a = _Api();
    await model(a).load();
    expect(File(learningSidecarPath(path)).existsSync(), isFalse);
    File(path).writeAsStringSync('[]');
    await model(a).load();
    final offline = model(null);
    await offline.load();
    expect(offline.translationOf('s1'), 'The house is big.');
    // Learning turned off for the book: kept, but not shown.
    final off = LearningModel(
      docId: 'd1',
      api: () => null,
      language: () => null,
      textPath: path,
    );
    await off.load();
    expect(off.translationOf('s1'), isNull);
    // No longer paired: gone from the phone too.
    a.reference = null;
    await model(a).load();
    expect(File(learningSidecarPath(path)).existsSync(), isFalse);
  });

  test('Norwegian is one language, however the book writes it', () async {
    final app = (await makeDeps(ConnStatus.connected)).app;
    for (final tag in ['nb', 'nb-NO', 'nn', 'no']) {
      final doc = DocSummary.fromJson({
        'id': 'd1',
        'language': tag,
        'learning': true,
      });
      expect(app.learningLanguage(doc), 'no', reason: tag);
    }
  });

  testWidgets('learning turned on while the book is open, seen when the '
      'computer is in reach again', (t) async {
    DocSummary? doc;
    await open(t, fetchDoc: () async => doc);
    expect(find.textContaining('The dog runs.'), findsNothing);
    doc = DocSummary.fromJson(const {
      'id': 'd1',
      'title': 'Libro',
      'language': 'es',
      'learning': true,
    });
    await player.refreshLearning();
    await t.pumpAndSettle();
    expect(find.textContaining('The dog runs.'), findsOneWidget);
  });

  testWidgets('more of the translation was made while the computer was out of '
      'reach', (t) async {
    final doc = DocSummary.fromJson(const {
      'id': 'd1',
      'title': 'Libro',
      'language': 'es',
      'learning': true,
    });
    final whole = _Api().reference;
    await open(
      t,
      fetchDoc: () async => doc,
      with_: _Api()
        ..reference = ReferenceText(
          language: 'en',
          machine: true,
          matches: whole!.matches.take(1).toList(),
        ),
    );
    expect(find.text('The dog runs.'), findsOneWidget);
    api.reference = whole;
    await player.refreshLearning();
    await t.pumpAndSettle();
    expect(find.text('The dog runs. The house is big.'), findsOneWidget);
    // Nothing new: the text on screen is not laid out again.
    final shown = player.learning!.reference;
    api.reference = _Api().reference;
    await player.refreshLearning();
    expect(player.learning!.reference, same(shown));
  });

  testWidgets('a long sentence of the word list is read whole', (t) async {
    final base = await makeDeps(ConnStatus.connected);
    final sentence = 'La casa es grande. ' * 40;
    api = _Api()
      ..words = [
        SavedWord(
          language: 'es',
          lemma: 'casa',
          known: false,
          sentence: sentence,
        ),
      ];
    await t.pumpWidget(
      Deps(
        app: _App(base.app, api),
        downloads: base.downloads,
        uploads: base.uploads,
        tracker: base.tracker,
        child: MaterialApp(
          home: WordsScreen(
            cacheFile: () async => throw const FileSystemException(),
            voiceBackend: FakeBackend.new,
          ),
        ),
      ),
    );
    await t.pumpAndSettle();
    await t.tap(find.text('casa'));
    for (var i = 0; i < 5; i++) {
      await t.runAsync(
        () => Future<void>.delayed(const Duration(milliseconds: 20)),
      );
      await t.pump();
    }
    expect(api.said, [sentence.trim()]);
  });

  testWidgets('the word list, also offline', (t) async {
    final tmp = Directory.systemTemp.createTempSync('words');
    addTearDown(() => tmp.deleteSync(recursive: true));
    final base = await makeDeps(ConnStatus.connected);
    api = _Api();
    final app = _App(base.app, api);
    Future<void> wait(WidgetTester t) async {
      for (var i = 0; i < 5; i++) {
        await t.runAsync(
          () => Future<void>.delayed(const Duration(milliseconds: 20)),
        );
        await t.pump();
      }
    }

    Future<void> show() async {
      await t.pumpWidget(
        Deps(
          key: UniqueKey(),
          app: app,
          downloads: base.downloads,
          uploads: base.uploads,
          tracker: base.tracker,
          child: MaterialApp(
            home: WordsScreen(
              cacheFile: () async => File('${tmp.path}/words.json'),
              voiceBackend: FakeBackend.new,
            ),
          ),
        ),
      );
      await wait(t);
    }

    await show();
    expect(find.text('casa'), findsOneWidget);
    expect(find.text('La casa es grande.'), findsOneWidget);
    app.online = false;
    api.words = const [
      SavedWord(language: 'es', lemma: 'casa', known: true),
      SavedWord(language: 'it', lemma: 'casa', known: false),
    ];
    await show();
    expect(find.text('casa'), findsOneWidget);
    // The computer comes in reach while the list is open.
    app
      ..online = true
      ..notifyListeners();
    await wait(t);
    expect(find.text('casa  · known'), findsOneWidget);
    expect(find.text('casa'), findsOneWidget);
    // It has no voice that can: that is said.
    await t.tap(find.text('casa'));
    await wait(t);
    expect(find.text('It could not be read out loud'), findsOneWidget);
    api.words = const [SavedWord(language: 'es', lemma: 'casa', known: false)];
    await show();
    await t.tap(find.byKey(const Key('word-menu-casa')));
    await t.pumpAndSettle();
    await t.tap(find.text('Remove from the list'));
    for (var i = 0; i < 5; i++) {
      await t.runAsync(
        () => Future<void>.delayed(const Duration(milliseconds: 20)),
      );
      await t.pumpAndSettle();
    }
    expect(find.text('casa'), findsNothing);
  });
}
