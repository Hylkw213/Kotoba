import 'dart:convert';
import 'dart:io';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:kotoba_companion/app.dart';
import 'package:kotoba_companion/logic/export_chapters.dart';
import 'package:kotoba_companion/player/left_off_text.dart';
import 'package:kotoba_companion/player/logic/timeline_map.dart';
import 'package:kotoba_companion/player/player_host.dart';
import 'package:kotoba_companion/player/player_screen.dart';
import 'package:kotoba_companion/player/player_store.dart';
import 'package:kotoba_companion/protocol/book_text.dart';
import 'package:kotoba_companion/protocol/models.dart';
import 'package:kotoba_companion/protocol/text_models.dart';
import 'package:kotoba_companion/state/home_tab.dart'
    show homeTab, kDownloadsTab, kLibraryTab;
import 'package:kotoba_companion/state/app_state.dart';
import 'package:kotoba_companion/state/export_tracker.dart';
import 'package:kotoba_companion/state/inbox_manager.dart';
import 'package:kotoba_companion/storage/download.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'history_test.dart' show doc;
import 'player_test.dart' show FakeBackend;
import 'widget_test.dart' show FakeApi, makeDeps;

StreamChunk chunk(int i, String chapter, {bool skipped = false}) => StreamChunk(
  id: 'c$i',
  index: i,
  sentenceIds: ['s$i'],
  textLength: 1500,
  chapterId: chapter,
  skipped: skipped,
);

const chapters = [
  BookChapter(id: 'cover', title: 'Cover', hasContent: false),
  BookChapter(id: 'a', title: 'One'),
  BookChapter(id: 'b', title: 'Two'),
  BookChapter(id: 'c', title: ''),
  BookChapter(id: 'notes', title: 'Notes'),
];
final chunks = [
  chunk(0, 'a'),
  chunk(1, 'a'),
  chunk(2, 'b'),
  chunk(3, 'c'),
  chunk(4, 'notes', skipped: true),
];

class _Api extends FakeApi {
  _Api(this.docs);
  final List<DocSummary> docs;
  List<ExportItem> exports = [];
  final started = <(String, List<String>?)>[];
  bool? askedPartial;
  Object? textError;

  @override
  Future<List<DocSummary>> listDocs() async => docs;
  @override
  Future<DocSummary> getDoc(String id) async => docs.first;
  @override
  Future<BookText> getBookText(String docId) async {
    final e = textError;
    textError = null;
    if (e != null) throw e;
    return const BookText(chapters: chapters);
  }

  @override
  Future<List<StreamChunk>> getChunks(
    String docId, {
    void Function(List<TextChunk> chunks)? onText,
  }) async => chunks;
  @override
  Future<List<double?>> getDurations(String d, String e, String v) async => [
    120,
    60,
    null,
    null,
    null,
  ];
  @override
  Future<List<ExportItem>> listExports(
    String docId, {
    bool partial = false,
  }) async {
    askedPartial = partial;
    return exports;
  }

  @override
  Future<String> startExport(
    String docId,
    String format, {
    List<String>? chapterIds,
  }) async {
    started.add((format, chapterIds));
    return 'new1';
  }

  @override
  Future<JobInfo> getJob(String jobId) async =>
      JobInfo(id: jobId, docId: 'b', status: 'running', progress: 10);
}

class _DoneApi extends _Api {
  _DoneApi(super.docs);
  @override
  Future<List<RunningExport>> runningExports() async => const [];
  @override
  Future<JobInfo> getJob(String jobId) async =>
      JobInfo(id: jobId, docId: 'b', status: 'done', progress: 100);
}

Download file(String id, {String? chapters, String? timeline}) => Download(
  exportId: id,
  docId: 'b',
  docTitle: 'Beta',
  format: 'm4b',
  filename: 'f.m4b',
  path: '/nonexistent/$id.m4b',
  sizeBytes: 1000,
  downloadedAt: DateTime(2026, 11, 1),
  timelinePath: timeline,
  chapters: chapters,
);

Timeline timeline() => Timeline.fromJson({
  'export_id': 'p',
  'doc_id': 'b',
  'duration_ms': 20000,
  'chapters': [
    {'title': 'Two', 'start_ms': 0, 'end_ms': 20000},
  ],
  'segments': [
    for (final (i, s) in ['b5:s0', 'b5:s1'].indexed)
      {
        'chunk_id': 'c$i',
        'sentence_id': s,
        'sentence_ids': [s],
        'start_ms': i * 10000,
        'end_ms': (i + 1) * 10000,
      },
  ],
});

void main() {
  group('the chapters to choose from', () {
    test('only those with something to read, numbered as in the file', () {
      final list = exportChapters(
        chapters: chapters,
        chunks: chunks,
        durations: [120, 60, null, null, null],
      );
      expect(list.map((c) => (c.position, c.id, c.title)), [
        (1, 'a', 'One'),
        (2, 'b', 'Two'),
        (3, 'c', 'Untitled'),
      ]);
      expect(list.first.ms, 180000);
      expect(list.first.missingMs, 0);
      expect(list[1].missingMs, list[1].ms); // estimated, not made yet
      expect(list[1].ms, 90000); // 1500 letters at the known pace
    });

    test('nothing before the start of the real content', () {
      final list = exportChapters(
        chapters: chapters,
        chunks: chunks,
        durations: [120, 60, 30, 30, null],
        startChapterId: 'a',
        startSentenceId: 's1',
      );
      expect(list.first.ms, 60000);
      expect(
        exportChapters(
          chapters: chapters,
          chunks: chunks,
          startChapterId: 'b',
        ).map((c) => (c.position, c.id)),
        [(1, 'b'), (2, 'c')],
      );
    });

    test('label: the same words as the computer', () {
      expect(chaptersLabel([2]), 'Chapter 2');
      expect(chaptersLabel([3, 4]), 'Chapters 3-4');
      expect(chaptersLabel([1, 3, 4, 5]), 'Chapters 1, 3-5');
      final odd = [for (var i = 1; i < 80; i += 2) i];
      expect(chaptersLabel(odd), '${odd.length} chapters');
    });
  });

  group('a file with some chapters', () {
    test('keeps which ones across a restart', () {
      final d = Download.fromJson(
        jsonDecode(jsonEncode(file('p', chapters: 'Chapter 2').toJson()))
            as Map<String, dynamic>,
      );
      expect(d.chapters, 'Chapter 2');
      expect(d.isWhole, isFalse);
      expect(Download.fromJson(file('w').toJson()).isWhole, isTrue);
      final e = TrackedExport.fromJson(
        TrackedExport(
          jobId: 'j',
          docId: 'b',
          title: 'Beta',
          format: 'm4b',
          startedAt: DateTime(2026),
          chapterIds: ['b'],
          chapters: 'Chapter 2',
        ).toJson(),
      );
      expect(e.chapterIds, ['b']);
      expect(e.name, 'Beta, Chapter 2');
    });

    test('has no place for a sentence outside it', () {
      final part = TimelineMap(timeline(), partial: true);
      expect(part.msForSentenceOrNext('b5:s1', 0), 10000);
      expect(part.msForSentenceOrNext('b1:s0', 0), isNull);
      final whole = TimelineMap(timeline());
      expect(whole.msForSentenceOrNext('b1:s0', 0), 0);
    });

    test('says nothing about how far the book is', () async {
      final dir = Directory.systemTemp.createTempSync('kotoba-ch');
      addTearDown(() => dir.deleteSync(recursive: true));
      final f = File('${dir.path}/t.json')
        ..writeAsStringSync(
          '{"export_id":"p","doc_id":"b","duration_ms":20000,'
          '"chapters":[],"segments":[]}',
        );
      final at = SavedPosition(10000, DateTime(2026));
      expect(
        await phoneProgress(
          file('half', chapters: 'Chapter 2', timeline: f.path),
          at,
        ),
        isNull,
      );
      expect(await phoneProgress(file('full', timeline: f.path), at), .5);
    });

    test('sent from the computer: neither blocks the book nor is blocked; '
        'its title is the book\'s', () async {
      final d = await makeDeps(ConnStatus.connected);
      InboxItem item(String id, String format, [String? chapters]) => InboxItem(
        id: id,
        exportId: id,
        docId: 'b',
        title: chapters == null ? 'Beta' : 'Beta - $chapters',
        format: format,
        chapters: chapters,
      );
      d.downloads.downloads.add(file('p', chapters: 'Chapter 2'));
      expect(shouldAutoDownload(item('1', 'mp3'), d.downloads), isTrue);
      d.downloads.downloads.add(file('w'));
      expect(shouldAutoDownload(item('1', 'mp3'), d.downloads), isFalse);
      expect(
        shouldAutoDownload(item('2', 'mp3', 'Chapter 3'), d.downloads),
        isTrue,
      );
      expect(bookTitleOf(item('2', 'mp3', 'Chapter 3')), 'Beta');
      expect(bookTitleOf(item('1', 'mp3')), 'Beta');
      expect(d.downloads.bookFile('b')?.exportId, 'w');
      expect(d.downloads.chaptersFile('b')?.exportId, 'p');
    });

    test('the file came before the news that it is done: no row is left '
        'behind', () async {
      final d = await makeDeps(ConnStatus.connected);
      d.app.api = _DoneApi([doc('b')]);
      d.tracker.add(
        TrackedExport(
          jobId: 'p',
          docId: 'b',
          title: 'Beta',
          format: 'm4b',
          startedAt: DateTime(2026),
        ),
      );
      d.downloads.downloads.add(file('p', chapters: 'Chapter 2'));
      await d.tracker.tick();
      expect(d.tracker.exports, isEmpty);
    });

    test('trying again asks for the same chapters', () async {
      final d = await makeDeps(ConnStatus.connected);
      final api = _Api([doc('b')]);
      d.app.api = api;
      d.tracker.add(
        TrackedExport(
          jobId: 'old',
          docId: 'b',
          title: 'Beta',
          format: 'mp3',
          startedAt: DateTime(2026),
          status: 'failed',
          chapterIds: ['b', 'c'],
          chapters: 'Chapters 2-3',
        ),
      );
      expect(await d.tracker.retry('old'), isTrue);
      expect(api.started.single.$1, 'mp3');
      expect(api.started.single.$2, ['b', 'c']);
      expect(d.tracker.byJob('new1')!.chapters, 'Chapters 2-3');
    });
  });

  group('on screen', () {
    tearDown(() => homeTab.value = kLibraryTab);

    Future<(Deps, _Api)> open(
      WidgetTester t, {
      String version = '0.3.0',
      ConnStatus status = ConnStatus.connected,
      List<Download> files = const [],
    }) async {
      t.view.physicalSize = const Size(1080, 2400);
      t.view.devicePixelRatio = 2.8125;
      addTearDown(t.view.reset);
      final base = await makeDeps(status);
      const beta = DocSummary(
        id: 'b',
        title: 'Beta',
        filename: 'b.epub',
        format: 'epub',
        status: 'ready',
        hasCover: false,
        engineId: 'kokoro',
        voiceId: 'af',
      );
      final api = _Api([beta]);
      // Its files are on this phone: it is in the Library.
      if (files.isNotEmpty) await base.downloads.library.add(beta);
      if (status == ConnStatus.connected) base.app.api = api;
      await base.app.desktopStore.saveDesktopVersion(version);
      base.downloads.downloads.addAll(files);
      final host = PlayerHost(
        app: base.app,
        store: PlayerStore(await SharedPreferences.getInstance()),
        backendFactory: FakeBackend.new,
        downloadsFor: (id) => [
          for (final d in base.downloads.downloads)
            if (d.docId == id) d,
        ],
      );
      addTearDown(host.close);
      final d = Deps(
        app: base.app,
        downloads: base.downloads,
        uploads: base.uploads,
        tracker: base.tracker,
        player: host,
        child: const SizedBox(),
      );
      await t.pumpWidget(KotobaApp(deps: d));
      await t.pumpAndSettle();
      return (d, api);
    }

    Future<void> settle(WidgetTester t) async {
      for (var i = 0; i < 6; i++) {
        await t.runAsync(
          () => Future<void>.delayed(const Duration(milliseconds: 10)),
        );
        await t.pump(const Duration(milliseconds: 300));
      }
    }

    /// Opens the player on the whole-book file, then its menu.
    Future<void> menu(WidgetTester t) async {
      homeTab.value = kLibraryTab;
      await settle(t);
      await t.tap(find.text('Beta').last);
      await settle(t);
      expect(find.byType(PlayerScreen), findsOneWidget);
      await t.tap(find.byKey(const Key('more')));
      await settle(t);
    }

    testWidgets('choose chapters: the computer makes only those', (t) async {
      final (d, api) = await open(t, files: [file('w')]);
      await menu(t);
      await t.tap(find.byKey(const Key('more-saveAudio')));
      await settle(t);
      await t.tap(find.byKey(const Key('save-saveChapters')));
      await settle(t);
      expect(find.text('Choose chapters'), findsOneWidget);
      expect(find.text('3 m · already made'), findsOneWidget);
      await t.tap(find.byKey(const Key('chapter-b')));
      await t.tap(find.byKey(const Key('chapter-c')));
      await t.tap(find.text('MP3'));
      await t.pump();
      await t.tap(find.textContaining('Save 2 chapters'));
      await settle(t);
      expect(api.askedPartial, isTrue);
      expect(api.started.single.$1, 'mp3');
      expect(api.started.single.$2, ['b', 'c']);
      expect(d.tracker.byJob('new1')!.chapters, 'Chapters 2-3');
    });

    testWidgets('every chapter is the whole book', (t) async {
      final (d, api) = await open(t, files: [file('w')]);
      await menu(t);
      await t.tap(find.byKey(const Key('more-saveAudio')));
      await settle(t);
      await t.tap(find.byKey(const Key('save-saveChapters')));
      await settle(t);
      await t.tap(find.byKey(const Key('chapters-all')));
      await t.pump();
      await t.tap(find.textContaining('Save the whole book'));
      await settle(t);
      expect(api.started, [('m4b', null)]);
      expect(d.tracker.byJob('new1')!.chapters, isNull);
    });

    testWidgets('a file of the same chapters is not made again', (t) async {
      final (_, api) = await open(
        t,
        files: [
          file('w'),
          file('p', chapters: 'Chapter 2'),
        ],
      );
      api.exports = [
        const ExportItem(
          jobId: 'p',
          status: 'done',
          progress: 100,
          format: 'm4b',
          chapterIds: ['b'],
          chapters: 'Chapter 2',
        ),
      ];
      await menu(t);
      await t.tap(find.byKey(const Key('more-saveAudio')));
      await settle(t);
      await t.tap(find.byKey(const Key('save-saveChapters')));
      await settle(t);
      await t.tap(find.byKey(const Key('chapter-b')));
      await t.pump();
      await t.tap(find.byKey(const Key('chapters-save')));
      await settle(t);
      expect(api.started, isEmpty);
      expect(find.text('Already on this phone'), findsOneWidget);
    });

    testWidgets('a file from before the book changed is made again', (t) async {
      final (_, api) = await open(
        t,
        files: [
          file('w'),
          file('p', chapters: 'Chapter 2'),
        ],
      );
      api.exports = [
        ExportItem.fromJson(const {
          'job_id': 'p',
          'status': 'done',
          'format': 'm4b',
          'chapter_ids': ['b'],
          'chapters_label': 'Chapter 2',
          'outdated': true,
        }),
      ];
      await menu(t);
      await t.tap(find.byKey(const Key('more-saveAudio')));
      await settle(t);
      await t.tap(find.byKey(const Key('save-saveChapters')));
      await settle(t);
      await t.tap(find.byKey(const Key('chapter-b')));
      await t.pump();
      await t.tap(find.byKey(const Key('chapters-save')));
      await settle(t);
      expect(api.started.single.$1, 'm4b');
      expect(api.started.single.$2, ['b']);
    });

    testWidgets('a failed list can be tried again', (t) async {
      final (_, api) = await open(t, files: [file('w')]);
      api.textError = const SocketException('gone');
      await menu(t);
      await t.tap(find.byKey(const Key('more-saveAudio')));
      await settle(t);
      await t.tap(find.byKey(const Key('save-saveChapters')));
      await settle(t);
      await t.tap(find.text('Try again'));
      await settle(t);
      expect(find.byKey(const Key('chapter-a')), findsOneWidget);
    });

    testWidgets('an older computer: says to update it', (t) async {
      final (_, api) = await open(t, version: '', files: [file('w')]);
      await menu(t);
      await t.tap(find.byKey(const Key('more-saveAudio')));
      await settle(t);
      // Said on the row in the save sheet, which is off.
      expect(find.text('Update Kotoba on your computer first'), findsOneWidget);
      await t.tap(find.byKey(const Key('save-saveChapters')));
      await settle(t);
      expect(find.byKey(const Key('chapters-save')), findsNothing);
      expect(api.started, isEmpty);
    });

    testWidgets('out of reach of the computer the Library plays it', (t) async {
      await open(
        t,
        status: ConnStatus.searching,
        files: [file('p', chapters: 'Chapter 2')],
      );
      homeTab.value = kLibraryTab;
      await settle(t);
      await t.tap(find.text('Beta').last);
      await settle(t);
      expect(find.byType(PlayerScreen), findsOneWidget);
      expect(find.text('Only chapter 2'), findsOneWidget);
    });

    testWidgets('Downloads: a row of its own that says which chapters, and '
        'the player too', (t) async {
      await open(
        t,
        files: [
          file('p', chapters: 'Chapters 3-4'),
          file('w'),
        ],
      );
      homeTab.value = kDownloadsTab;
      await settle(t);
      expect(find.byKey(const Key('book-b')), findsOneWidget);
      expect(find.byKey(const Key('book-p')), findsOneWidget);
      // Under the book, named by its chapters, not the title again (#294).
      expect(find.text('Chapters 3-4'), findsOneWidget);
      expect(find.text('Beta'), findsOneWidget);
      expect(
        t.getTopLeft(find.byKey(const Key('book-p'))).dy,
        greaterThan(t.getTopLeft(find.byKey(const Key('book-b'))).dy),
      );
      expect(find.textContaining('1 book · '), findsOneWidget);
      await t.tap(find.byKey(const Key('book-p')));
      await settle(t);
      expect(find.text('Only chapters 3-4'), findsOneWidget);
    });

    testWidgets('it does not hide saving the whole book', (t) async {
      final (d, _) = await open(t, files: [file('p', chapters: 'Chapter 2')]);
      homeTab.value = kDownloadsTab;
      await settle(t);
      await t.tap(find.byKey(const Key('book-p')));
      await settle(t);
      await t.tap(find.byKey(const Key('more')));
      await settle(t);
      expect(find.byKey(const Key('more-download')), findsOneWidget);
      await t.tap(find.byKey(const Key('more-saveAudio')));
      await settle(t);
      expect(find.byKey(const Key('save-saveM4b')), findsOneWidget);
      expect(d.player!.current!.reaches('elsewhere'), isFalse);
    });
  });
}
