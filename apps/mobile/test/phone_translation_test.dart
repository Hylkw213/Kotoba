import 'dart:convert';
import 'dart:io';

import 'package:crypto/crypto.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:kotoba_companion/protocol/book_text.dart';
import 'package:kotoba_companion/protocol/text_models.dart';
import 'package:kotoba_companion/screens/translation_screen.dart';
import 'package:kotoba_companion/state/local_books.dart';
import 'package:kotoba_companion/state/phone_translation.dart';
import 'package:kotoba_companion/translate/engines.dart';
import 'package:kotoba_companion/translate/model_store.dart';
import 'package:kotoba_companion/translate/models.dart';
import 'package:shared_preferences/shared_preferences.dart';

const gb = 1000 * 1000 * 1000;
String catalogText() => File('assets/firefox_models.json').readAsStringSync();

class FakeEngine implements TranslationEngine {
  final asked = <String>[];
  bool closed = false;
  @override
  int get batch => 4;
  @override
  Future<List<String>> translate(List<String> s) async {
    asked.addAll(s);
    return [for (final x in s) x.toUpperCase()];
  }

  @override
  Future<void> close() async => closed = true;
}

void main() {
  final catalog = TranslationCatalog.fromJson(catalogText());

  test('Firefox goes through English, Hy-MT3 is one model', () {
    List<String>? ids(TranslationModel m, String a, String b) =>
        catalog.packs(m, a, b)?.map((k) => k.id).toList();
    expect(ids(TranslationModel.firefox, 'es-ES', 'en'), ['firefox-es-en']);
    expect(ids(TranslationModel.firefox, 'es', 'nl'), [
      'firefox-es-en',
      'firefox-en-nl',
    ]);
    expect(ids(TranslationModel.firefox, 'zh-TW', 'en'), [
      'firefox-zh-Hant-en',
    ]);
    expect(ids(TranslationModel.firefox, 'no', 'en'), ['firefox-nb-en']);
    expect(ids(TranslationModel.firefox, 'la', 'en'), isNull);
    expect(ids(TranslationModel.firefox, 'en-US', 'en'), isNull);
    expect(ids(TranslationModel.hymt, 'ja', 'nl'), ['hy-mt3-1.8b-q4']);
  });

  test('every Firefox model has a config with files that exist', () {
    for (final k in catalog.all(TranslationModel.firefox)) {
      final names = {for (final f in k.files) f.name};
      final said = RegExp(
        r'[\w.-]+\.(?:bin|spm)',
      ).allMatches(FirefoxEngine.config(k)).map((m) => m[0]!);
      expect(names.containsAll(said), isTrue, reason: k.id);
      expect(said.toSet(), names, reason: k.id);
    }
  });

  test('an engine that stops says why, for the log', () async {
    final dir = await Directory.systemTemp.createTemp('kt');
    addTearDown(() => dir.delete(recursive: true));
    final program = File('${dir.path}/engine')
      ..writeAsStringSync('#!/bin/sh\necho "no matrices here" >&2\nexit 3\n');
    await Process.run('chmod', ['+x', program.path]);
    final pack = catalog.packs(TranslationModel.firefox, 'es', 'en')!.single;
    final e = FirefoxEngine(program: program.path, folders: [(pack, dir.path)]);
    await expectLater(
      e.translate(['Hola.']),
      throwsA(
        isA<TranslationFailed>().having(
          (f) => f.detail,
          'detail',
          allOf(contains('exit code 3'), contains('no matrices here')),
        ),
      ),
    );
  });

  test('a phone with too little memory is told so', () {
    expect(memoryFit(TranslationModel.hymt, 3 * gb), MemoryFit.tooLittle);
    expect(memoryFit(TranslationModel.hymt, 4 * gb), MemoryFit.tight);
    expect(memoryFit(TranslationModel.hymt, 8 * gb), MemoryFit.fine);
    expect(memoryFit(TranslationModel.firefox, 3 * gb), MemoryFit.fine);
  });

  test('a sentence cut over two chunks is one again', () {
    const chunks = [
      TextChunk(
        id: 'c0',
        index: 0,
        text: 'Uno 😀. Dos y',
        sentenceIds: ['s0', 's1'],
        charStart: 10,
        charEnd: 22,
      ),
      TextChunk(
        id: 'c1',
        index: 1,
        text: 'medio.',
        sentenceIds: ['s1'],
        charStart: 23,
        charEnd: 29,
      ),
    ];
    const book = BookText(
      sentences: {'s0': SentenceRange(10, 16), 's1': SentenceRange(17, 29)},
    );
    expect(sentencesOf(chunks, book).map((s) => s.text), [
      'Uno 😀.',
      'Dos y medio.',
    ]);
  });

  test('it starts where the reader is', () {
    final done = {5, 6};
    List<int> next({int? ahead}) =>
        nextToTranslate(10, done.contains, place: 5, batch: 4, ahead: ahead);
    expect(next(ahead: 3), [7]);
    expect(next(), [7, 8, 9, 0]);
  });

  test('a stopped download goes on, and a damaged one is refused', () async {
    HttpOverrides.global = null; // a real server, on this computer
    final dir = await Directory.systemTemp.createTemp('kt');
    addTearDown(() => dir.delete(recursive: true));
    final body = List.generate(5000, (i) => i % 251);
    final ranges = <String?>[];
    final server = await HttpServer.bind('127.0.0.1', 0);
    addTearDown(() => server.close(force: true));
    server.listen((q) async {
      final range = q.headers.value('range');
      ranges.add(range);
      final at = int.parse(
        RegExp(r'bytes=(\d+)-').firstMatch(range ?? '')?[1] ?? '0',
      );
      q.response.statusCode = range == null ? 200 : 206;
      q.response.add(body.sublist(at));
      await q.response.close();
    });
    ModelPack pack(String id, String sum) => ModelPack(id, [
      ModelFile('m.bin', 5000, sum, 'http://127.0.0.1:${server.port}/m'),
    ]);
    final store = ModelStore(baseDir: dir);
    final good = pack('good', sha256.convert(body).toString());
    await Directory(store.pathOf(good)).create(recursive: true);
    await File(
      '${store.pathOf(good)}/m.bin.part',
    ).writeAsBytes(body.sublist(0, 2000));
    expect(store.has(good), isFalse);
    expect(store.bytesOf(good), 2000);
    expect(await store.download(good), isTrue);
    expect(ranges, ['bytes=2000-']);
    expect(store.has(good), isTrue);
    final bad = pack('bad', 'nope');
    await expectLater(store.download(bad), throwsA(isA<ModelDownloadFailed>()));
    expect(store.bytesOf(bad), 0);
    await store.delete(good);
    expect(store.bytesOf(good), 0);
  });

  group('with a book', () {
    late Directory dir;
    late PhoneTranslation t;
    late FakeEngine engine;
    late String id;
    Future<void> setUpBook({int memory = 3 * gb}) async {
      SharedPreferences.setMockInitialValues({});
      dir = await Directory.systemTemp.createTemp('kt');
      final books = LocalBooks(baseDir: dir);
      id = (await books.add(
        '../../samples/quijote-es.epub',
        filename: 'quijote-es.epub',
      )).id;
      await File('${dir.path}/libkotoba_bergamot.so').create();
      engine = FakeEngine();
      t = PhoneTranslation(
        prefs: await SharedPreferences.getInstance(),
        books: books,
        store: ModelStore(baseDir: dir),
        host: () async => (programs: dir.path, memory: memory, free: 5 * gb),
        temp: () async => dir,
        catalog: () async => catalogText(),
        engine:
            (
              model, {
              required packs,
              required store,
              required to,
              required programs,
              required temp,
            }) => engine,
      );
      await t.load();
    }

    tearDown(() async {
      t.dispose();
      await Future<void>.delayed(const Duration(milliseconds: 50));
      await dir.delete(recursive: true);
    });

    /// Sparse files of the right size: enough for [ModelStore.has].
    void pretend(TranslationModel m) {
      for (final k in t.catalog!.packs(m, 'es', 'en')!) {
        Directory(t.store.pathOf(k)).createSync(recursive: true);
        for (final f in k.files) {
          File('${t.store.pathOf(k)}/${f.name}').openSync(mode: FileMode.write)
            ..truncateSync(f.bytes)
            ..closeSync();
        }
      }
    }

    Future<void> until(bool Function() f) async {
      for (var i = 0; i < 200 && !f(); i++) {
        await Future<void>.delayed(const Duration(milliseconds: 20));
      }
      expect(f(), isTrue);
    }

    const how = BookTranslation(
      model: TranslationModel.firefox,
      from: 'es',
      to: 'en',
    );

    test('stays ahead of the reader, and goes on after a restart', () async {
      await setUpBook();
      pretend(TranslationModel.firefox);
      await t.translate(id, how);
      await until(() => t.done >= PhoneTranslation.ahead && !t.working);
      expect(t.done, lessThan(t.total));
      final r = t.referenceOf(id)!;
      expect(r.machine, isTrue);
      expect(r.matches.length, t.done);
      final done = t.done;
      // Opened again in the player: what there is stays on screen.
      await t.open(id);
      expect(t.referenceOf(id), same(r));
      engine = FakeEngine();
      await t.retry(); // the same as opening it again
      await until(() => t.done == done);
      expect(engine.asked, isEmpty);
      await t.remove(id);
      expect(t.of(id), isNull);
      expect(t.referenceOf(id), isNull);
      expect(
        Directory(
          '${dir.path}/local_books/$id',
        ).listSync().where((f) => f.path.contains('translation')),
        isEmpty,
      );
    });

    test('without its model it says so', () async {
      await setUpBook();
      await t.translate(id, how);
      await until(() => t.error != null);
      expect(t.error, contains('Firefox is not on this phone'));
    });

    testWidgets('shows what each model takes', (tester) async {
      tester.view.physicalSize = const Size(1080, 4200);
      tester.view.devicePixelRatio = 2.6;
      addTearDown(tester.view.reset);
      await tester.runAsync(setUpBook);
      final book = t.books.doc(id)!;
      await tester.pumpWidget(
        MaterialApp(
          home: TranslationScreen(translation: t, book: book),
        ),
      );
      await tester.runAsync(() => Future<void>.delayed(Duration.zero));
      await tester.pumpAndSettle();
      expect(find.text('35.3 MB'), findsOneWidget);
      expect(find.text('1.3 GB'), findsOneWidget);
      expect(find.text('Not downloaded'), findsNWidgets(2));
      expect(find.text('Models use 0 B · 4.7 GB free'), findsOneWidget);
      expect(find.textContaining('too little to run it'), findsOneWidget);
      expect(find.text('Download 35.3 MB and translate'), findsOneWidget);
    });
  });

  test('the settings of a book survive', () {
    const a = BookTranslation(
      model: TranslationModel.hymt,
      from: 'ja',
      to: 'nl',
      whole: true,
    );
    final b = BookTranslation.fromJson(jsonDecode(jsonEncode(a.toJson())))!;
    expect((b.model, b.from, b.to, b.whole), (a.model, a.from, a.to, a.whole));
  });
}
