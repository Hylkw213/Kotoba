// Adding a book to learn with from the phone (#325): which book is which,
// what is sent to the computer, and what the page says meanwhile.
import 'dart:io';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:kotoba_companion/app.dart';
import 'package:kotoba_companion/connect/connect_service.dart';
import 'package:kotoba_companion/logic/learning_pair.dart';
import 'package:kotoba_companion/protocol/kotoba_api.dart';
import 'package:kotoba_companion/protocol/learning.dart';
import 'package:kotoba_companion/protocol/models.dart';
import 'package:kotoba_companion/screens/learning_pair_screen.dart';
import 'package:kotoba_companion/state/app_state.dart';
import 'package:kotoba_companion/state/learning_pair_model.dart';
import 'package:kotoba_companion/storage/download.dart';

import 'widget_test.dart' show FakeApi, makeDeps;

DocSummary book(
  String id,
  String? language, {
  String? author,
  String status = 'ready',
  bool learning = false,
}) => DocSummary(
  id: id,
  title: 'Book $id',
  filename: '$id.epub',
  format: 'epub',
  status: status,
  hasCover: false,
  author: author,
  language: language,
  learning: learning,
);

class _Api extends FakeApi {
  _Api(this.docs);
  List<DocSummary> docs;
  final calls = <String>[];
  final references = <String, ReferenceState>{};
  bool old = false;
  List<String> reads = ['en'];
  DictionaryChoice? dictionary;
  DictionaryProgress? getting;

  /// What the computer makes of an uploaded file, by name.
  final reading = <String, DocSummary>{};

  @override
  Future<List<DocSummary>> listDocs() async => docs;
  @override
  Future<List<PhoneCollection>> listCollections() async => const [];
  @override
  Future<DesktopQueue> desktopQueue() async => const DesktopQueue();
  @override
  Future<List<VoiceModel>> listModels() async => const [
    VoiceModel(
      id: 'k',
      displayName: 'K',
      state: 'ready',
      languages: ['es', 'en', 'nl'],
    ),
  ];
  @override
  Future<List<EngineInfo>> listEngines() async => const [];
  @override
  Future<Map<String, dynamic>> getSettings() async => {'languages_read': reads};
  @override
  Future<void> putSettings(Map<String, Object> values) async =>
      calls.add('settings $values');
  @override
  Future<List<LearningAsset>> learningModels() async => old
      ? throw ApiException(404, '')
      : const [
          LearningAsset(id: 'matcher', downloaded: false, sizeMb: 485),
          LearningAsset(id: 'translator', downloaded: true, sizeMb: 2960),
        ];
  @override
  Future<ReferenceState?> getReference(String docId) async => references[docId];
  @override
  Future<ReferenceState?> setReference(
    String docId, {
    String? bookId,
    String? translateTo,
  }) async {
    calls.add('reference $docId ${bookId ?? 'to $translateTo'}');
    return references[docId] = ReferenceState(
      docId: docId,
      language: translateTo ?? 'en',
      status: ReferenceStatus.running,
      stage: translateTo == null ? 'matching' : 'translating',
      percent: 40,
      bookId: bookId,
      bookTitle: bookId == null ? null : 'Book $bookId',
      machine: bookId == null,
    );
  }

  @override
  Future<void> removeReference(String docId) async {
    calls.add('remove $docId');
    references.remove(docId);
  }

  @override
  Future<void> retryReference(String docId) async => calls.add('retry $docId');
  @override
  Future<void> setLearning(String docId, bool on) async {
    calls.add('learning $docId $on');
    docs = [
      for (final d in docs)
        d.id == docId ? book(d.id, d.language, learning: on) : d,
    ];
  }

  @override
  Future<DocSummary> getDoc(String id) async =>
      docs.firstWhere((d) => d.id == id);

  @override
  Future<void> keepBook(String docId) async => calls.add('keep $docId');
  @override
  Future<DictionaryChoice?> dictionaryFor(String language) async => dictionary;
  @override
  Future<DictionaryProgress?> dictionaryProgress(String l, String r) async =>
      getting;
  @override
  Future<void> installDictionary(String learning, String reading) async {
    calls.add('dictionary $learning $reading');
    getting = (installed: false, percent: 30, error: null);
  }

  @override
  Future<DocSummary> updateDetails(String id, Map<String, Object?> u) async {
    calls.add('details $id $u');
    final now = book(id, u['language'] as String?);
    docs = [for (final d in docs) d.id == id ? now : d];
    return now;
  }

  @override
  Future<DocSummary> uploadDocument(
    File file, {
    String? filename,
    String? mime,
    bool reuse = false,
    ProgressCallback? onProgress,
    CancelToken? cancel,
    Duration stall = kStallTimeout,
    Duration responseTimeout = const Duration(seconds: 60),
  }) async {
    final d = reading[filename]!;
    docs = [...docs, book(d.id, null, status: 'extracting')];
    return docs.last;
  }

  /// The computer has read every file in.
  void readIn() => docs = [
    for (final d in docs)
      reading.values.where((r) => r.id == d.id).firstOrNull ?? d,
  ];
}

Future<Deps> _deps(_Api api) async {
  final deps = await makeDeps(ConnStatus.connected);
  deps.app.api = api;
  return deps;
}

/// The page as the Library opens it; returns what it answers with.
Future<List<DocSummary?>> _open(
  WidgetTester t,
  Deps deps, {
  DocSummary? book,
}) async {
  t.view.physicalSize = const Size(1080, 2400);
  t.view.devicePixelRatio = 2.625;
  addTearDown(t.view.reset);
  final answers = <DocSummary?>[];
  await t.pumpWidget(
    Deps(
      app: deps.app,
      downloads: deps.downloads,
      tracker: deps.tracker,
      uploads: deps.uploads,
      child: MaterialApp(
        home: Builder(
          builder: (context) => TextButton(
            onPressed: () async =>
                answers.add(await showLearningPair(context, book: book)),
            child: const Text('open'),
          ),
        ),
      ),
    ),
  );
  await t.tap(find.text('open'));
  await _settle(t);
  return answers;
}

/// pumpAndSettle never ends beside a bar that keeps moving.
Future<void> _settle(WidgetTester t) async {
  for (var i = 0; i < 8; i++) {
    await t.pump(const Duration(milliseconds: 100));
  }
}

Future<void> _tap(WidgetTester t, String key) async {
  await t.ensureVisible(find.byKey(Key(key)));
  await t.pump();
  await t.tap(find.byKey(Key(key)));
  await _settle(t);
}

Finder _inPlace(String side, String text) => find.descendant(
  of: find.byKey(Key('pair-$side')),
  matching: find.text(text),
);

/// Leaves the page, so its timers stop.
Future<void> _close(WidgetTester t) async {
  await t.pumpWidget(const SizedBox());
  await t.pump(const Duration(seconds: 3));
}

void main() {
  group('rules', () {
    final es = book('es', 'es'),
        en = book('en', 'en-US'),
        nl = book('nl', 'nl');

    test('the book in the language read best is the translation', () {
      expect(isTurned(en, es, ['en']), isTrue);
      expect(isTurned(es, en, ['en']), isFalse);
      // Both read: Dutch better than English.
      expect(isTurned(nl, en, ['nl', 'en']), isTrue);
      expect(isTurned(en, nl, ['nl', 'en']), isFalse);
      // One on its own.
      expect(isTurned(en, null, ['en']), isTrue);
      expect(isTurned(es, null, ['en']), isFalse);
      // Unknown languages stay as they came.
      expect(isTurned(book('x', null), es, ['en']), isFalse);
    });

    test('what cannot be a pair', () {
      expect(pairProblem(es, en), isNull);
      expect(pairProblem(es, es), contains('same file twice'));
      expect(pairProblem(es, book('e2', 'es-MX')), contains('Both are in'));
    });

    test('a match under 45% is another book', () {
      ReferenceState r(double c, {bool machine = false}) => ReferenceState(
        docId: 'a',
        language: 'en',
        status: ReferenceStatus.ready,
        covered: c,
        machine: machine,
      );
      expect(looksWrong(r(.28)), isTrue);
      expect(looksWrong(r(.82)), isFalse);
      expect(looksWrong(r(.1, machine: true)), isFalse);
    });

    test('languages read: the setting, else the phone and English', () {
      expect(languagesRead(['de'], 'nl'), ['de']);
      expect(languagesRead(const [], 'nl'), ['nl', 'en']);
      expect(languagesRead(null, 'en'), ['en']);
    });

    test('books to choose from', () {
      final docs = [
        en,
        es,
        nl,
        book('learned', 'es', learning: true),
        book('busy', 'es', status: 'extracting'),
        book('fi', 'fi'),
      ];
      expect(booksToLearn(docs, ['en'], {'es', 'nl', 'en'}).map((d) => d.id), [
        'es',
        'nl',
        'en',
      ]);
      expect(editionCandidates(es, docs, ['en']).map((d) => d.id), [
        'en',
        'fi',
        'nl',
      ]);
      final mine = book('a', 'es', author: 'A');
      expect(
        editionGuesses(
          mine,
          [
            book('b', 'en', author: 'A'),
            book('c', 'fr', author: 'A'),
            book('d', 'en', author: 'B'),
          ],
          ['en'],
        ).map((d) => d.id),
        ['b'],
      );
    });
  });

  group('two files at once', () {
    /// Real files and copying need real time.
    Future<LearningPairModel> model(WidgetTester t, _Api api) async {
      final deps = await _deps(api);
      final m = LearningPairModel(
        app: deps.app,
        uploads: deps.uploads,
        phoneLanguage: 'en',
        pollEvery: const Duration(milliseconds: 20),
      );
      addTearDown(m.dispose);
      return m;
    }

    Future<void> until(bool Function() ok) async {
      for (var i = 0; i < 200 && !ok(); i++) {
        await Future<void>.delayed(const Duration(milliseconds: 10));
      }
      expect(ok(), isTrue);
    }

    testWidgets('are sent, kept, and sorted once they are read', (t) async {
      await t.runAsync(() async {
        final api = _Api([])
          ..reading['english.txt'] = book('e', 'en')
          ..reading['spanish.txt'] = book('s', 'es');
        final m = await model(t, api);
        await until(() => m.loaded);
        final dir = Directory.systemTemp.createTempSync('pair');
        addTearDown(() => dir.deleteSync(recursive: true));
        final files = [
          for (final n in ['english.txt', 'spanish.txt'])
            (
              path: (File('${dir.path}/$n')..writeAsStringSync('Text $n')).path,
              name: n,
              mime: null,
            ),
        ];
        await m.take(files);
        await until(() => m.ours is BookPlace && m.theirs is BookPlace);
        expect(m.isComplete, isFalse); // still being read
        api.readIn();
        await until(() => m.isComplete);
        expect(m.ourBook!.id, 's');
        expect(m.theirBook!.id, 'e');
        expect(api.calls, containsAll(['keep e', 'keep s']));
        expect(m.download?.id, 'matcher');
        expect(await m.start(translation: true), isTrue);
        expect(api.calls.skip(2), ['reference s e', 'learning s true']);
      });
    });

    testWidgets('three files, and a file that is no book', (t) async {
      await t.runAsync(() async {
        final m = await model(t, _Api([]));
        await until(() => m.loaded);
        const f = (path: '/nowhere/a.txt', name: 'a.txt', mime: null);
        await m.take([f, f, f]);
        expect(m.problem, contains('two files at most'));
        expect(m.isEmpty, isTrue);
        await m.take([f], PairSide.ours);
        expect((m.ours! as FilePlace).error, contains("Couldn't open"));
        expect(m.isComplete, isFalse);
      });
    });
  });

  testWidgets('two books from the library, then their progress', (t) async {
    final api = _Api([book('es', 'es'), book('en', 'en')])..reads = [];
    final answers = await _open(t, await _deps(api));
    FilledButton add() => t.widget(find.byKey(const Key('pair-add')));
    expect(add().onPressed, isNull);

    await _tap(t, 'pair-library-ours');
    await _tap(t, 'pick-es');
    expect(_inPlace('ours', 'Book es'), findsOneWidget);
    expect(find.byKey(const Key('pair-add-alone')), findsOneWidget);
    await _tap(t, 'pair-library-theirs');
    expect(find.byKey(const Key('pick-es')), findsNothing);
    await _tap(t, 'pick-en');
    expect(find.textContaining('485'), findsOneWidget);
    expect(find.byKey(const Key('pair-add-alone')), findsNothing);
    await _tap(t, 'pair-add');
    expect(api.calls, [
      'reference es en',
      'settings {languages_read: [en]}',
      'learning es true',
    ]);
    expect(find.text('Added to Language learning'), findsOneWidget);
    expect(find.text('Matching the sentences 40%'), findsOneWidget);

    api.references['es'] = const ReferenceState(
      docId: 'es',
      language: 'en',
      status: ReferenceStatus.ready,
      covered: .93,
      bookId: 'en',
    );
    await t.pump(const Duration(seconds: 2));
    await _settle(t);
    expect(find.textContaining('93% of the sentences'), findsOneWidget);
    await _tap(t, 'added-read');
    expect(answers.single?.id, 'es');
    await _close(t);
  });

  testWidgets('a machine translation, in another language than the book', (
    t,
  ) async {
    final api = _Api([book('es', 'es')])..reads = ['es', 'nl'];
    await _open(t, await _deps(api), book: book('es', 'es'));
    await _tap(t, 'pair-machine');
    expect(find.text('Dutch'), findsOneWidget);
    expect(find.byKey(const Key('pair-swap')), findsNothing);
    await _tap(t, 'pair-add');
    expect(api.calls, ['reference es to nl', 'learning es true']);
    expect(find.text('Translating into Dutch 40%'), findsOneWidget);
    await _close(t);
  });

  testWidgets('the same language twice is said, and put right by hand', (
    t,
  ) async {
    final api = _Api([book('a', 'en'), book('b', 'en')]);
    await _open(t, await _deps(api));
    // The translation first: nothing to leave out yet.
    await _tap(t, 'pair-library-theirs');
    await _tap(t, 'pick-b');
    await _tap(t, 'pair-library-ours');
    await _tap(t, 'pick-a');
    expect(find.textContaining('Both are in English'), findsOneWidget);
    expect(
      t.widget<FilledButton>(find.byKey(const Key('pair-add'))).onPressed,
      isNull,
    );
    await _tap(t, 'pair-language-a');
    await t.scrollUntilVisible(
      find.text('Dutch').last,
      200,
      scrollable: find.byType(Scrollable).last,
    );
    await t.tap(find.text('Dutch').last);
    await _settle(t);
    expect(api.calls, ['details a {language: nl}']);
    expect(find.byKey(const Key('pair-problem')), findsNothing);
    await _tap(t, 'pair-swap');
    expect(_inPlace('ours', 'Book b'), findsOneWidget);
    await _close(t);
  });

  testWidgets('without a translation', (t) async {
    final api = _Api([book('es', 'es')]);
    await _open(t, await _deps(api), book: book('es', 'es'));
    await _tap(t, 'pair-add-alone');
    expect(api.calls, ['learning es true']);
    expect(find.text('It has no translation yet.'), findsOneWidget);
    await _close(t);
  });

  testWidgets('a translation it had before is not made again', (t) async {
    final api = _Api([book('es', 'es'), book('en', 'en')])
      ..references['es'] = const ReferenceState(
        docId: 'es',
        language: 'en',
        status: ReferenceStatus.ready,
        covered: .9,
        bookId: 'en',
      );
    await _open(t, await _deps(api), book: book('es', 'es'));
    expect(_inPlace('theirs', 'Book en'), findsOneWidget);
    expect(find.byKey(const Key('pair-download')), findsNothing);
    await _tap(t, 'pair-add');
    expect(api.calls, ['learning es true']);
    await _close(t);
  });

  testWidgets('not the same book: another one is asked for', (t) async {
    final es = book('es', 'es', learning: true);
    final api = _Api([es, book('en', 'en'), book('nl', 'nl')])
      ..references['es'] = const ReferenceState(
        docId: 'es',
        language: 'en',
        status: ReferenceStatus.ready,
        covered: .2,
        bookId: 'en',
        bookTitle: 'Book en',
      );
    await _open(t, await _deps(api), book: es);
    expect(find.text('Translation'), findsOneWidget);
    expect(find.byKey(const Key('added-wrong')), findsOneWidget);
    await _tap(t, 'added-choose');
    expect(find.text('Choose a translation'), findsOneWidget);
    // The book itself stays; Back goes to its translation again.
    expect(_inPlace('ours', 'Choose another'), findsNothing);
    await t.binding.handlePopRoute();
    await _settle(t);
    expect(find.byKey(const Key('added-wrong')), findsOneWidget);
    await _tap(t, 'added-choose');
    await _tap(t, 'pair-library-theirs');
    await _tap(t, 'pick-nl');
    await _tap(t, 'pair-add');
    expect(api.calls, ['reference es nl']);
    await _close(t);
  });

  testWidgets('its translation: failed, tried again, removed', (t) async {
    final es = book('es', 'es', learning: true);
    final api = _Api([es])
      ..references['es'] = const ReferenceState(
        docId: 'es',
        language: 'en',
        status: ReferenceStatus.failed,
        error: 'no space',
        machine: true,
      );
    await _open(t, await _deps(api), book: es);
    expect(find.textContaining('no space'), findsOneWidget);
    await _tap(t, 'added-retry');
    await _tap(t, 'added-remove');
    await _tap(t, 'confirm-remove-translation');
    expect(api.calls, ['retry es', 'remove es']);
    expect(find.text('Add a translation'), findsOneWidget);
    await _close(t);
  });

  testWidgets('the dictionary is offered and got', (t) async {
    final es = book('es', 'es', learning: true);
    final api = _Api([es])
      ..dictionary = const DictionaryChoice(
        language: 'en',
        installed: false,
        name: 'Wiktionary',
        sizeMb: 20,
      );
    await _open(t, await _deps(api), book: es);
    await _tap(t, 'get-dictionary');
    expect(api.calls, ['dictionary es en']);
    expect(find.text('Getting the dictionary 30%'), findsOneWidget);
    api
      ..getting = null
      ..dictionary = const DictionaryChoice(
        language: 'en',
        installed: true,
        name: 'Wiktionary',
      );
    await t.pump(const Duration(seconds: 2));
    await _settle(t);
    expect(find.textContaining('dictionary'), findsNothing);
    await _close(t);
  });

  testWidgets('a computer that is too old says so', (t) async {
    await _open(t, await _deps(_Api([])..old = true));
    expect(find.byKey(const Key('pair-too-old')), findsOneWidget);
    await _close(t);
  });

  test('a new translation on the computer reaches the phone, progress not', () {
    // As the api publishes it to the phone's stream.
    expect(
      ConnectService.changedReference({
        'doc_id': 'es',
        'text_changed': true,
        'reference': null,
      }),
      'es',
    );
    expect(
      ConnectService.changedReference({'doc_id': 'es', 'text_changed': false}),
      isNull,
    );
    expect(ConnectService.changedReference(null), isNull);
  });

  testWidgets('a book added to Learning is in the phone\'s Library, also '
      'when that shows Full audio', (t) async {
    t.view.physicalSize = const Size(1600, 2400);
    t.view.devicePixelRatio = 2;
    addTearDown(t.view.reset);
    final api = _Api([book('es', 'es'), book('en', 'en')]);
    final deps = await _deps(api);
    await deps.downloads.library.add(book('en', 'en'));
    deps.downloads.downloads.add(
      Download(
        exportId: 'x',
        docId: 'en',
        docTitle: 'Book en',
        format: 'm4b',
        filename: 'en.m4b',
        path: '/nowhere/en.m4b',
        sizeBytes: 1,
        downloadedAt: DateTime(2026),
      ),
    );
    await t.pumpWidget(KotobaApp(deps: deps));
    await _settle(t);
    expect(find.text('Full audio  1'), findsOneWidget);
    await _tap(t, 'send-book');
    await _tap(t, 'add-learn');
    await _tap(t, 'pair-library-ours');
    await t.tap(find.text('Book es'));
    await _settle(t);
    await _tap(t, 'pair-add-alone');
    expect(find.text('Added to Language learning'), findsOneWidget);
    // Closed without reading: it is there all the same.
    await t.pageBack();
    await _settle(t);
    expect(deps.downloads.library.doc('es')?.learning, isTrue);
    expect(find.text('All books  2'), findsOneWidget);
    expect(find.text('Book es'), findsWidgets);

    // The shelf: past the audio filter, which comes back after it.
    await _tap(t, 'audio-filter');
    await _tap(t, 'dropdown-chip-AudioFilter.full');
    expect(find.text('Book es'), findsNothing);
    expect(find.text('Language learning  1'), findsOneWidget);
    await _tap(t, 'shelf-learning');
    expect(find.text('Book es'), findsOneWidget);
    expect(find.text('Book en'), findsNothing);
    expect(find.byKey(const Key('shelf-add-learning')), findsOneWidget);

    // Its menu on the phone.
    await t.longPress(find.text('Book es'));
    await _settle(t);
    expect(find.byKey(const Key('phone-book-translation')), findsOneWidget);
    await _tap(t, 'phone-book-unlearn');
    expect(api.calls.last, 'learning es false');
    expect(find.text('Book es'), findsNothing);
    await t.tap(find.text('Undo'));
    await _settle(t);
    expect(api.calls.last, 'learning es true');
    expect(find.text('Book es'), findsOneWidget);
    await _tap(t, 'shelf-learning');
    expect(find.text('Full audio  1'), findsOneWidget);
    await _close(t);
  });

  testWidgets('a book only the phone has goes to the computer', (t) async {
    t.view.physicalSize = const Size(1080, 2400);
    t.view.devicePixelRatio = 2.625;
    addTearDown(t.view.reset);
    final api = _Api([])..reading['faro.epub'] = book('faro', 'es');
    final deps = await _deps(api);
    final dir = Directory.systemTemp.createTempSync('kotoba-faro');
    addTearDown(() => dir.deleteSync(recursive: true));
    final file = File('${dir.path}/faro.epub')
      ..writeAsBytesSync([0x50, 0x4B, 3, 4, 0]);
    await t.pumpWidget(
      Deps(
        app: deps.app,
        downloads: deps.downloads,
        tracker: deps.tracker,
        uploads: deps.uploads,
        child: MaterialApp(
          home: LearningPairScreen(
            file: (path: file.path, name: 'faro.epub', mime: null),
          ),
        ),
      ),
    );
    for (
      var i = 0;
      i < 100 && _inPlace('ours', 'Book faro').evaluate().isEmpty;
      i++
    ) {
      // Real files, and the page asking the computer again.
      await t.runAsync(() => Future.delayed(const Duration(milliseconds: 5)));
      await t.pump(const Duration(milliseconds: 200));
      api.readIn();
    }
    expect(_inPlace('ours', 'Book faro'), findsOneWidget);
    await _close(t);
  });

  testWidgets('out of the computer\'s reach the menu has no Learning', (
    t,
  ) async {
    final deps = await makeDeps(ConnStatus.searching);
    await deps.downloads.library.add(book('es', 'es', learning: true));
    await t.pumpWidget(KotobaApp(deps: deps));
    await _settle(t);
    await t.longPress(find.text('Book es').first);
    await _settle(t);
    expect(find.byKey(const Key('phone-book-remove')), findsOneWidget);
    expect(find.byKey(const Key('phone-book-unlearn')), findsNothing);
    await _close(t);
  });
}
