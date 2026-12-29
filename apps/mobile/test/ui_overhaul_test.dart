import 'dart:io';
import 'dart:typed_data';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:kotoba_companion/screens/downloads_screen.dart';
import 'package:kotoba_companion/state/home_tab.dart'
    show homeTab, kDownloadsTab;
import 'package:kotoba_companion/logic/download_text.dart';
import 'package:kotoba_companion/app.dart';
import 'package:kotoba_companion/app_info.dart';
import 'package:kotoba_companion/logic/library_view.dart';
import 'package:kotoba_companion/player/player_host.dart';
import 'package:kotoba_companion/player/player_screen.dart';
import 'package:kotoba_companion/player/player_store.dart';
import 'package:kotoba_companion/protocol/friendly_error.dart';
import 'package:kotoba_companion/protocol/models.dart';
import 'package:kotoba_companion/screens/computer_settings_screen.dart';
import 'package:kotoba_companion/screens/settings_screen.dart';
import 'package:kotoba_companion/state/app_state.dart';
import 'package:kotoba_companion/state/chunk_downloader.dart';
import 'package:kotoba_companion/storage/chunk_store.dart';
import 'package:kotoba_companion/storage/download.dart';
import 'package:kotoba_companion/widgets/cover.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'history_test.dart' show doc;
import 'player_test.dart' show FakeBackend;
import 'widget_test.dart' show FakeApi, makeDeps, showComputer;

class _Api extends FakeApi {
  _Api(this.docs, {this.exports = const []});
  final List<DocSummary> docs;
  final List<ExportItem> exports;
  SynthesisProgress? synth;
  DesktopQueue queue = const DesktopQueue();
  @override
  Future<DesktopQueue> desktopQueue() async => queue;
  @override
  Future<JobInfo> getJob(String jobId) async =>
      JobInfo(id: jobId, docId: 'b', status: 'running', progress: 10);

  final started = <(String, String)>[];
  @override
  Future<String> startExport(
    String docId,
    String format, {
    List<String>? chapterIds,
  }) async {
    started.add((docId, format));
    return 'new1';
  }

  final stopped = <String>[];
  @override
  Future<void> stopSynthesizeAll(String docId) async => stopped.add(docId);
  @override
  Future<SynthesisProgress> synthesisProgress(
    String docId, {
    String? engineId,
    String? voiceId,
  }) async => synth ?? const SynthesisProgress(total: 10, ready: 10);
  @override
  Future<List<DocSummary>> listDocs() async => docs;
  @override
  Future<List<ExportItem>> listExports(
    String docId, {
    bool partial = false,
  }) async => exports;
  @override
  Future<DocSummary> getDoc(String id) async =>
      docs.firstWhere((d) => d.id == id);
}

Download dl(String docId, String format, {String? exportId, int size = 1000}) =>
    Download(
      exportId: exportId ?? '$docId-$format',
      docId: docId,
      docTitle: 'Title $docId',
      format: format,
      filename: 'f.$format',
      path: '/nonexistent/$docId.$format',
      sizeBytes: size,
      downloadedAt: DateTime(2026, 11, 1),
    );

Future<(Deps, FakeBackend)> deps(
  WidgetTester t, {
  ConnStatus status = ConnStatus.connected,
  List<DocSummary> docs = const [],
  List<ExportItem> exports = const [],
  bool withPlayer = false,
  List<String> onPhone = const [],
}) async {
  t.view.physicalSize = const Size(1080, 2400);
  t.view.devicePixelRatio = 2.8125;
  addTearDown(t.view.reset);
  final base = await makeDeps(status);
  if (status == ConnStatus.connected) {
    base.app.api = _Api(docs, exports: exports);
  }
  // The books on this phone: the Library (#344).
  await t.runAsync(
    () => base.downloads.library.addAll([
      for (final d in docs)
        if (onPhone.contains(d.id)) d,
    ]),
  );
  final backend = FakeBackend();
  PlayerHost? host;
  if (withPlayer) {
    final prefs = await SharedPreferences.getInstance();
    host = PlayerHost(
      app: base.app,
      store: PlayerStore(prefs),
      backendFactory: () => backend,
    );
    addTearDown(host.close);
  }
  return (
    Deps(
      app: base.app,
      downloads: base.downloads,
      uploads: base.uploads,
      tracker: base.tracker,
      player: host,
      child: const SizedBox(),
    ),
    backend,
  );
}

void main() {
  group('search and sort logic', () {
    final a = doc('a', title: 'Zebra Tales', progress: .2);
    final b = doc('b', title: 'apple pie', progress: .9);
    final c = doc('c', title: 'Mango', finished: true, progress: 1);
    final d = doc('d', title: 'Kiwi');
    final e = doc('e', title: 'Preparing one', status: 'extracting');
    final all = [a, b, c, d, e];

    test('filter matches every word in title or file name', () {
      expect(filterDocs(all, 'zebra').map((x) => x.id), ['a']);
      expect(filterDocs(all, ' PIE apple ').map((x) => x.id), ['b']);
      expect(filterDocs(all, 'c.epub').map((x) => x.id), ['c']);
      expect(filterDocs(all, ''), all);
      expect(filterDocs(all, 'nothing'), isEmpty);
    });

    test('title sort ignores case; unready books last', () {
      expect(sortDocs(all, LibrarySort.title).map((x) => x.id), [
        'b', // apple
        'd',
        'c',
        'a',
        'e',
      ]);
    });

    test('progress sort: in progress (most first), unstarted, finished', () {
      expect(sortDocs(all, LibrarySort.progress).map((x) => x.id), [
        'b',
        'a',
        'd',
        'c',
        'e',
      ]);
    });

    test('recent sort: timed first (newest first), then api order', () {
      final t1 = doc('t1', active: '2026-11-01T00:00:00Z');
      final t2 = doc('t2', active: '2026-11-10T00:00:00Z');
      final r = sortDocs(
        [d, t1, t2, e],
        LibrarySort.recent,
        phoneTimes: {'d': DateTime.utc(2026, 11, 12)},
      );
      expect(r.map((x) => x.id), ['d', 't2', 't1', 'e']);
    });
  });

  group('library screen', () {
    final docs = [
      doc('a', title: 'Zebra Tales', progress: .2),
      doc('b', title: 'Apple Pie', progress: .9),
      doc('c', title: 'Mango'),
    ];

    Future<void> open(WidgetTester t, Deps d, {String tab = 'Library'}) async {
      await t.pumpWidget(KotobaApp(deps: d));
      await t.pumpAndSettle();
      if (tab == 'Computer') {
        await showComputer(t);
      } else {
        await t.tap(
          find.descendant(
            of: find.byType(NavigationBar),
            matching: find.text(tab),
          ),
        );
        await t.pumpAndSettle();
      }
    }

    final all = ['a', 'b', 'c'];

    // Books sit in a grid: reading order is row first, then column.
    double y(WidgetTester t, String title) {
      final p = t.getTopLeft(find.text(title).last);
      return p.dy * 1000 + p.dx;
    }

    testWidgets('search filters by title and clears', (t) async {
      final (d, _) = await deps(t, docs: docs, onPhone: all);
      await open(t, d);
      expect(find.text('Mango'), findsOneWidget);
      await t.tap(find.byKey(const Key('search-button')));
      await t.pumpAndSettle();
      await t.enterText(find.byKey(const Key('search-field')), 'zeb');
      await t.pumpAndSettle();
      expect(find.text('Zebra Tales'), findsOneWidget);
      expect(find.text('Mango'), findsNothing);
      expect(find.byKey(const Key('continue-rail')), findsNothing);
      await t.enterText(find.byKey(const Key('search-field')), 'qqq');
      await t.pumpAndSettle();
      expect(find.byKey(const Key('no-matches')), findsOneWidget);
      await t.tap(find.byKey(const Key('search-button'))); // close
      await t.pumpAndSettle();
      expect(find.text('Mango'), findsOneWidget);
    });

    testWidgets('sort menu reorders the list', (t) async {
      final (d, _) = await deps(t, docs: docs, onPhone: all);
      await open(t, d);
      await t.tap(find.byKey(const Key('sort-button')));
      await t.pumpAndSettle();
      await t.tap(find.byKey(const Key('sort-title')));
      await t.pumpAndSettle();
      expect(y(t, 'Apple Pie'), lessThan(y(t, 'Mango')));
      expect(y(t, 'Mango'), lessThan(y(t, 'Zebra Tales')));
      await t.tap(find.byKey(const Key('sort-button')));
      await t.pumpAndSettle();
      await t.tap(find.byKey(const Key('sort-progress')));
      await t.pumpAndSettle();
      expect(y(t, 'Apple Pie'), lessThan(y(t, 'Zebra Tales')));
      expect(y(t, 'Zebra Tales'), lessThan(y(t, 'Mango')));
    });

    testWidgets('Add a book is an app bar action, not a floating button; '
        'the Computer tab sends one to the computer', (t) async {
      final many = [
        for (var i = 0; i < 30; i++) doc('x$i', title: 'Book number $i'),
      ];
      final (d, _) = await deps(
        t,
        docs: many,
        onPhone: [for (final b in many) b.id],
      );
      await open(t, d);
      expect(find.byType(FloatingActionButton), findsNothing);
      final send = find.byKey(const Key('send-book'));
      expect(send, findsOneWidget);
      expect(
        find.descendant(of: find.byType(AppBar), matching: send),
        findsOneWidget,
      );
      expect(find.byTooltip('Add a book'), findsOneWidget);
      await showComputer(t);
      expect(find.byTooltip('Send a book to your computer'), findsOneWidget);
    });

    testWidgets('Continue: a downloaded book opens in the player, paused', (
      t,
    ) async {
      final (d, backend) = await deps(
        t,
        docs: [
          doc(
            'a',
            title: 'Alpha',
            progress: .1,
            active: '2026-11-01T00:00:00Z',
          ),
          doc('b', title: 'Beta', progress: .5, active: '2026-11-10T00:00:00Z'),
        ],
        withPlayer: true,
        onPhone: ['a', 'b'],
      );
      d.downloads.downloads.add(dl('b', 'm4b'));
      await open(t, d);
      await t.tap(find.byKey(const Key('continue-b')));
      await t.pump();
      await t.pump(const Duration(milliseconds: 500));
      await t.pump(const Duration(milliseconds: 500));
      expect(find.byType(PlayerScreen), findsOneWidget);
      expect(backend.playing, isFalse); // opening is not starting
      expect(d.player!.current?.download.docId, 'b');
      await t.runAsync(() => d.player!.close());
      await t.pump(const Duration(seconds: 30));
    });

    testWidgets('the Continue card follows the computer\'s place on a '
        'library bump and on coming back to the foreground (#246)', (t) async {
      final books = [
        doc('a', title: 'Alpha', progress: .2, active: '2026-11-01T00:00:00Z'),
      ];
      final (d, _) = await deps(t, docs: books, onPhone: ['a']);
      await open(t, d);
      double bar() => t
          .widget<LinearProgressIndicator>(
            find.descendant(
              of: find.byKey(const Key('continue-progress-a')),
              matching: find.byType(LinearProgressIndicator),
            ),
          )
          .value!;
      expect(bar(), closeTo(.2, 1e-9));
      // The computer moved the place on: its doc.position event bumps.
      books[0] = doc(
        'a',
        title: 'Alpha',
        progress: .89,
        active: '2026-11-02T00:00:00Z',
      );
      d.app.bumpLibrary();
      await t.pumpAndSettle();
      expect(bar(), closeTo(.89, 1e-9));
      // Back from the background: read again, no pull to refresh.
      books[0] = doc(
        'a',
        title: 'Alpha',
        progress: .95,
        active: '2026-11-03T00:00:00Z',
      );
      d.app.didChangeAppLifecycleState(AppLifecycleState.resumed);
      await t.pumpAndSettle();
      expect(bar(), closeTo(.95, 1e-9));
    });

    testWidgets('offline: the Library stays as it is; the computer\'s books '
        'say it is out of reach (#344)', (t) async {
      final (d, _) = await deps(
        t,
        docs: [
          doc(
            'a',
            title: 'Alpha',
            progress: .1,
            active: '2026-11-01T00:00:00Z',
          ),
          doc('b', title: 'Beta'),
        ],
        withPlayer: true,
        onPhone: ['a'],
      );
      await open(t, d);
      expect(find.byKey(const Key('continue-a')), findsOneWidget); // online
      expect(find.text('Beta'), findsNothing); // only on the computer
      d.app.status = ConnStatus.searching;
      d.app.notifyListeners();
      await t.pump();
      expect(find.byKey(const Key('continue-a')), findsOneWidget);
      expect(find.byKey(const Key('library-unreachable')), findsNothing);
      // Its name stays, as out of reach.
      expect(
        find.bySemanticsLabel(RegExp('^Not connected to ')),
        findsOneWidget,
      );
      // Back online: the computer's books again.
      d.app.status = ConnStatus.connected;
      d.app.notifyListeners();
      await t.pumpAndSettle();
      await showComputer(t);
      expect(find.text('Beta'), findsOneWidget);
      // Out of reach while they show: they say so.
      d.app.status = ConnStatus.searching;
      d.app.notifyListeners();
      await t.pump();
      await t.pump(const Duration(milliseconds: 500));
      expect(find.byKey(const Key('library-unreachable')), findsOneWidget);
      expect(find.text('Beta'), findsNothing);
      await t.runAsync(() => d.player!.close());
      await t.pump(const Duration(seconds: 30));
    });

    testWidgets('a book still being prepared says so instead of opening', (
      t,
    ) async {
      final (d, _) = await deps(
        t,
        docs: [doc('p', title: 'Pending', status: 'extracting')],
        withPlayer: true,
      );
      await open(t, d, tab: 'Computer');
      await t.tap(find.text('Pending').last);
      await t.pump();
      expect(
        find.text('Still being prepared on your computer'),
        findsOneWidget,
      );
      expect(find.byType(PlayerScreen), findsNothing);
    });

    testWidgets('holding a Continue book shows its menu', (t) async {
      final (d, _) = await deps(
        t,
        docs: [
          doc(
            'a',
            title: 'Alpha',
            progress: .1,
            active: '2026-11-01T00:00:00Z',
          ),
        ],
        onPhone: ['a'],
      );
      await open(t, d);
      await t.longPress(find.byKey(const Key('continue-a')));
      await t.pumpAndSettle();
      expect(find.byKey(const Key('phone-book-menu')), findsOneWidget);
      expect(find.byKey(const Key('phone-book-remove')), findsOneWidget);
      expect(find.byKey(const Key('selection-bar')), findsNothing);
    });

    testWidgets('select books: long-press, tap to toggle, select all', (
      t,
    ) async {
      final (d, _) = await deps(t, docs: docs);
      await open(t, d, tab: 'Computer');
      await t.longPress(find.text('Mango').last);
      await t.pumpAndSettle();
      expect(find.byKey(const Key('selection-bar')), findsOneWidget);
      expect(find.text('1 selected'), findsOneWidget);
      // In selection mode a tap toggles instead of opening the book.
      await t.tap(find.text('Apple Pie').last);
      await t.pumpAndSettle();
      expect(find.byType(PlayerScreen), findsNothing);
      expect(find.byKey(const Key('cannot-play')), findsNothing);
      expect(find.text('2 selected'), findsOneWidget);
      await t.tap(find.text('Apple Pie').last);
      await t.pumpAndSettle();
      expect(find.text('1 selected'), findsOneWidget);
      await t.tap(find.byKey(const Key('select-all')));
      await t.pumpAndSettle();
      expect(find.text('3 selected'), findsOneWidget);
      await t.tap(find.byKey(const Key('select-all'))); // all -> none
      await t.pumpAndSettle();
      expect(find.text('Select books'), findsOneWidget);
      final prepare = t.widget<InkResponse>(
        find.byKey(const Key('prepare-selected')),
      );
      expect(prepare.onTap, isNull);
      await t.tap(find.byKey(const Key('selection-close')));
      await t.pumpAndSettle();
      expect(find.byKey(const Key('selection-bar')), findsNothing);
    });

    testWidgets('the Select action enters selection mode', (t) async {
      final (d, _) = await deps(t, docs: docs);
      await open(t, d, tab: 'Computer');
      await t.tap(find.byKey(const Key('select-button')));
      await t.pumpAndSettle();
      expect(find.byKey(const Key('selection-bar')), findsOneWidget);
      expect(find.byKey(const Key('select-badge-a')), findsOneWidget);
      // Back leaves selection mode rather than the screen.
      await t.binding.handlePopRoute();
      await t.pumpAndSettle();
      expect(find.byKey(const Key('selection-bar')), findsNothing);
    });
  });

  group('player menu', () {
    Future<void> open(WidgetTester t, Deps d) async {
      await t.pumpWidget(KotobaApp(deps: d));
      await t.pumpAndSettle();
      await t.tap(
        find.descendant(
          of: find.byType(NavigationBar),
          matching: find.text('Library'),
        ),
      );
      await t.pumpAndSettle();
    }

    testWidgets('offers bookmarks and the formats not yet on the phone; '
        'Save as MP3 starts preparing it', (t) async {
      final (d, _) = await deps(
        t,
        docs: [
          doc('b', title: 'Beta', progress: .5, active: '2026-11-10T00:00:00Z'),
        ],
        withPlayer: true,
        onPhone: ['b'],
      );
      d.downloads.downloads.add(dl('b', 'm4b'));
      await open(t, d);
      await t.tap(find.byKey(const Key('continue-b')));
      await t.pump();
      await t.pump(const Duration(milliseconds: 500));
      await t.pump(const Duration(milliseconds: 500));
      expect(find.byType(PlayerScreen), findsOneWidget);
      await t.tap(find.byKey(const Key('more')));
      for (var i = 0; i < 4; i++) {
        await t.pump(const Duration(milliseconds: 300)); // menu opens
      }
      // (No bookmark store in this test host, so no Bookmarks entry.)
      expect(find.byKey(const Key('more-bookmarks')), findsNothing);
      // The M4B is already here; nothing to download part by part either.
      expect(find.byKey(const Key('more-download')), findsNothing);
      // The three saves are one entry, with a sheet behind it (#293).
      await t.tap(find.byKey(const Key('more-saveAudio')));
      for (var i = 0; i < 4; i++) {
        await t.pump(const Duration(milliseconds: 300)); // sheet opens
      }
      expect(find.byKey(const Key('save-saveM4b')), findsNothing);
      expect(find.byKey(const Key('save-saveMp3')), findsOneWidget);
      await t.tap(find.byKey(const Key('save-saveMp3')));
      await t.pump(const Duration(milliseconds: 400)); // sheet closes, fires
      await t.runAsync(
        () => Future<void>.delayed(const Duration(milliseconds: 50)),
      );
      await t.pump(const Duration(milliseconds: 400));
      expect((d.app.api! as _Api).started, [('b', 'mp3')]);
      expect(d.tracker.byJob('new1'), isNotNull);
      expect(
        find.text('Preparing your audiobook — follow it in Downloads'),
        findsOneWidget,
      );
      await t.tap(find.byKey(const Key('player-close')));
      await t.pump(const Duration(milliseconds: 500));
      await t.runAsync(() => d.player!.close());
      await t.pump(const Duration(seconds: 30));
      d.tracker.dispose(); // stops polling the export it started
      await t.pumpWidget(const SizedBox());
    });
  });

  group('downloads screen', () {
    testWidgets('one row per downloaded book: time and size, no format '
        'chips; Play and Delete behind the check button', (t) async {
      final (d, _) = await deps(t, withPlayer: true);
      d.downloads.downloads
        ..add(dl('a', 'm4b', size: 5 * 1024 * 1024))
        ..add(dl('a', 'mp3', size: 1024 * 1024))
        ..add(dl('b', 'm4b', size: 2 * 1024 * 1024));
      await t.pumpWidget(KotobaApp(deps: d));
      await t.pumpAndSettle();
      await t.tap(find.text('Downloads').last);
      await t.pumpAndSettle();
      expect(find.byType(DownloadsScreen), findsOneWidget);
      expect(find.byKey(const Key('book-a')), findsOneWidget);
      expect(find.byKey(const Key('book-b')), findsOneWidget);
      expect(find.text('Title a'), findsOneWidget); // one row, one title
      expect(find.byType(ActionChip), findsNothing);
      expect(find.textContaining('parts'), findsNothing);
      expect(find.text('6.0 MB'), findsOneWidget); // both files of a
      expect(find.text('2.0 MB'), findsOneWidget);
      expect(find.byKey(const Key('storage-total')), findsOneWidget);
      expect(find.text('2 books · 8.0 MB'), findsOneWidget);
      await t.tap(find.byKey(const Key('more-a')));
      await t.pumpAndSettle();
      expect(find.byKey(const Key('sheet-play')), findsOneWidget);
      expect(find.byKey(const Key('delete-m4b')), findsOneWidget);
      expect(find.byKey(const Key('delete-mp3')), findsOneWidget);
      await t.tap(find.byKey(const Key('delete-mp3')));
      await t.pumpAndSettle();
      expect(find.text('Delete from this phone?'), findsOneWidget); // confirm
    });

    testWidgets('two files of one format and the copy in parts can be told '
        'apart when deleting', (t) async {
      final (d, _) = await deps(t, withPlayer: true);
      final dir = Directory.systemTemp.createTempSync('kotoba-two');
      addTearDown(() => dir.deleteSync(recursive: true));
      d.downloads.downloads
        ..add(dl('a', 'm4b', exportId: 'x2', size: 3 * 1024 * 1024))
        ..add(dl('a', 'm4b', exportId: 'x1', size: 2 * 1024 * 1024));
      final b = BookDownloader(
        docId: 'a',
        title: 'Title a',
        store: ChunkStore(dir),
        api: () => null,
      )..status = BookDownloadStatus.complete;
      addTearDown(b.dispose);
      d.downloads.books['a'] = b;
      await t.pumpWidget(KotobaApp(deps: d));
      await t.pumpAndSettle();
      await t.tap(find.text('Downloads').last);
      await t.pumpAndSettle();
      await t.tap(find.byKey(const Key('more-a')));
      await t.pumpAndSettle();
      expect(t.takeException(), isNull);
      expect(find.byKey(const Key('delete-m4b')), findsOneWidget);
      expect(find.byKey(const Key('delete-m4b-x1')), findsOneWidget);
      expect(find.textContaining('MB · saved Sun, Nov 1'), findsNWidgets(2));
      expect(find.text('Delete the copy saved in parts'), findsOneWidget);
      expect(find.text('Delete download'), findsNothing);
    });

    testWidgets('a book marked unfinished elsewhere is not Finished here '
        '(#344)', (t) async {
      final (d, _) = await deps(t, docs: [doc('a', finished: true)]);
      d.downloads.downloads.add(dl('a', 'm4b'));
      await t.pumpWidget(KotobaApp(deps: d));
      await t.pumpAndSettle();
      await t.tap(find.text('Downloads').last);
      await t.pumpAndSettle();
      expect(find.textContaining('Finished'), findsOneWidget);
      // Marked unfinished (in the Library, or on the computer).
      final api = d.app.api! as _Api;
      api.docs[0] = doc('a');
      d.app.bumpLibrary();
      await t.pumpAndSettle();
      expect(find.textContaining('Finished'), findsNothing);
    });

    testWidgets('deleting an unfinished download the phone queued takes it '
        "out of the computer's queue; a finished one, or one the desktop "
        "user queued, doesn't", (t) async {
      final (d, _) = await deps(t, docs: [doc('a'), doc('b'), doc('c')]);
      final dir = Directory.systemTemp.createTempSync('kotoba-del');
      addTearDown(() => dir.deleteSync(recursive: true));
      for (final (id, st, mine) in [
        ('a', BookDownloadStatus.waiting, true),
        ('b', BookDownloadStatus.complete, true),
        ('c', BookDownloadStatus.waiting, false),
      ]) {
        d.downloads.books[id] = BookDownloader(
          docId: id,
          title: id,
          store: ChunkStore(dir),
          api: () => null,
          queuedByPhone: mine,
        )..status = st;
      }
      await t.runAsync(() async {
        await d.downloads.deleteBook('a');
        await d.downloads.deleteBook('b');
        await d.downloads.deleteBook('c');
      });
      expect((d.app.api! as _Api).stopped, ['a']);
    });

    testWidgets('sections: downloading vs preparing on the computer, with '
        "the computer's queue", (t) async {
      final (d, _) = await deps(
        t,
        docs: [
          doc('a', title: 'Alpha'),
          doc('b', title: 'Beta'),
          doc('q', title: 'Queued Only'),
        ],
      );
      (d.app.api! as _Api).queue = const DesktopQueue(
        items: [
          DesktopQueueItem(
            docId: 'b',
            title: 'Beta',
            position: 0,
            state: 'generating',
            total: 200,
            ready: 90,
            etaS: 600,
          ),
          DesktopQueueItem(
            docId: 'q',
            title: 'Queued Only',
            position: 1,
            state: 'queued',
            total: 100,
            ready: 0,
          ),
        ],
      );
      final dir = Directory.systemTemp.createTempSync('kotoba-sections');
      addTearDown(() => dir.deleteSync(recursive: true));
      BookDownloader book(String id, String title, BookDownloadStatus st) {
        final b = BookDownloader(
          docId: id,
          title: title,
          store: ChunkStore(dir),
          api: () => null,
        );
        b.progress = const ChunkProgress(
          saved: 10,
          total: 200,
          bytes: 1024 * 1024,
          preparing: 110,
        );
        b.status = st;
        d.downloads.books[id] = b;
        addTearDown(b.dispose);
        return b;
      }

      // a: parts are coming to the phone; b: the computer is still making it.
      book('a', 'Alpha', BookDownloadStatus.transferring);
      book('b', 'Beta', BookDownloadStatus.waiting);
      await t.pumpWidget(KotobaApp(deps: d));
      await t.pump();
      homeTab.value = kDownloadsTab;
      await t.pump();
      await t.pump(const Duration(milliseconds: 100));

      double y(Finder f) => t.getTopLeft(f).dy;
      // Like the desktop's Queue: what the computer is making now in a
      // card, then what arrives on the phone, then the rest of the line.
      expect(find.text('Preparing'), findsOneWidget);
      expect(find.text('Downloading'), findsOneWidget);
      expect(find.text('Up next'), findsOneWidget);
      final card = find.byKey(const Key('preparing-card'));
      expect(
        find.descendant(of: card, matching: find.byKey(const Key('parts-b'))),
        findsOneWidget,
      );
      final downloadingY = y(find.text('Downloading'));
      final upNextY = y(find.text('Up next'));
      expect(y(find.byKey(const Key('parts-b'))), lessThan(downloadingY));
      expect(y(find.byKey(const Key('parts-a'))), greaterThan(downloadingY));
      expect(y(find.byKey(const Key('parts-a'))), lessThan(upNextY));
      // The computer's side for b on its quiet line; the phone's is the ring.
      expect(
        find.text(timeLeftText(const Duration(minutes: 10))),
        findsOneWidget,
      );
      expect(find.text('45%'), findsOneWidget);
      expect(find.byKey(const Key('parts-text-b')), findsOneWidget);
      // a and b have the same copy on the phone.
      expect(find.text('1.0 MB · your computer is 45% done'), findsNWidgets(2));
      expect(find.textContaining('parts'), findsNothing);
      // A queued book this phone isn't downloading shows too, with its place.
      expect(y(find.byKey(const Key('queue-q'))), greaterThan(upNextY));
      expect(find.text('#2'), findsOneWidget);
      expect(find.byKey(const Key('queue-b')), findsNothing); // shown once
      // Netflix-style circles: the phone's copy as a ring on its books, a
      // download button on the one that isn't coming to the phone.
      expect(find.byKey(const Key('ring-a')), findsOneWidget);
      expect(find.byKey(const Key('ring-b')), findsOneWidget);
      expect(find.byTooltip('Pause download'), findsNWidgets(2));
      await t.tap(find.byKey(const Key('download-q')));
      await t.pump();
      expect(d.downloads.books.containsKey('q'), isTrue);
      // Stopped in the test's own zone (its loop runs on fake time).
      d.downloads.books.remove('q')!.dispose();
      await t.pump();
      d.downloads.books.clear();
      await t.pumpWidget(const SizedBox());
    });
  });

  group('settings screen', () {
    testWidgets('the computer has a page of its own; no Reconnect '
        'while connected; About has the version', (t) async {
      final (d, _) = await deps(t);
      await t.pumpWidget(KotobaApp(deps: d));
      await t.pumpAndSettle();
      await t.tap(find.text('Settings').last);
      await t.pumpAndSettle();
      expect(find.byType(SettingsScreen), findsOneWidget);
      expect(find.byKey(const Key('reconnect')), findsNothing);
      expect(find.byKey(const Key('fingerprint')), findsNothing);
      await t.tap(find.byKey(const Key('about')));
      await t.pumpAndSettle();
      expect(find.text('Version $appVersion'), findsOneWidget);
      await t.pageBack();
      await t.pumpAndSettle();
      await t.tap(find.byKey(const Key('computer')));
      await t.pumpAndSettle();
      expect(find.byKey(const Key('pair-again')), findsOneWidget);
      expect(find.byKey(const Key('fingerprint')), findsOneWidget);
      expect(find.text('ab'), findsOneWidget);
    });

    testWidgets('forgetting the computer asks, then goes back to Settings', (
      t,
    ) async {
      final (d, _) = await deps(t);
      await t.pumpWidget(KotobaApp(deps: d));
      await t.pumpAndSettle();
      await t.tap(find.text('Settings').last);
      await t.pumpAndSettle();
      await t.tap(find.byKey(const Key('computer')));
      await t.pumpAndSettle();
      await t.tap(find.byKey(const Key('forget-computer')));
      await t.pumpAndSettle();
      await t.tap(find.text('Cancel'));
      await t.pumpAndSettle();
      expect(d.app.isPaired, isTrue);
      await t.tap(find.byKey(const Key('forget-computer')));
      await t.pumpAndSettle();
      await t.tap(find.text('Forget'));
      await t.pumpAndSettle();
      expect(d.app.isPaired, isFalse);
      expect(find.byType(ComputerSettingsScreen), findsNothing);
      expect(t.takeException(), isNull);
    });

    testWidgets('Reconnect appears when not connected', (t) async {
      final (d, _) = await deps(t, status: ConnStatus.searching);
      await t.pumpWidget(KotobaApp(deps: d));
      await t.pump();
      await t.tap(find.text('Settings').last);
      await t.pumpAndSettle();
      expect(find.byKey(const Key('reconnect')), findsOneWidget);
    });

    test('app version matches pubspec', () {
      final line = File(
        'pubspec.yaml',
      ).readAsLinesSync().firstWhere((l) => l.startsWith('version:'));
      expect(line.split(':')[1].trim().split('+').first, appVersion);
    });
  });

  group('copy and offline covers', () {
    test('friendly errors never mention ffmpeg or "export"', () {
      for (final raw in ['ffmpeg crashed', 'boom', 'cancelled', null]) {
        final s = friendlyExportError(raw).summary.toLowerCase();
        expect(s, isNot(contains('ffmpeg')));
        expect(s, isNot(contains('export')));
      }
    });

    testWidgets('a saved cover shows without a connection', (t) async {
      final (d, _) = await deps(t, status: ConnStatus.searching);
      // 1x1 transparent PNG.
      final png = Uint8List.fromList(const [
        0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a, 0x00, 0x00, 0x00, //
        0x0d, 0x49, 0x48, 0x44, 0x52, 0x00, 0x00, 0x00, 0x01, 0x00, 0x00,
        0x00, 0x01, 0x08, 0x06, 0x00, 0x00, 0x00, 0x1f, 0x15, 0xc4, 0x89,
        0x00, 0x00, 0x00, 0x0d, 0x49, 0x44, 0x41, 0x54, 0x78, 0x9c, 0x63,
        0xf8, 0xff, 0xff, 0x3f, 0x00, 0x05, 0xfe, 0x02, 0xfe, 0xa7, 0x35,
        0x81, 0x84, 0x00, 0x00, 0x00, 0x00, 0x49, 0x45, 0x4e, 0x44, 0xae,
        0x42, 0x60, 0x82,
      ]);
      d.downloads.downloads.add(dl('offline-doc', 'm4b'));
      await t.runAsync(() => d.downloads.saveCover('offline-doc', png));
      expect(d.app.api, isNull);
      late Uint8List? got;
      await t.runAsync(() async {
        got = await loadCover(d, 'offline-doc');
      });
      expect(got, png);
      expect(cachedCover('offline-doc'), png);
      // Deleting the last download removes the saved cover.
      await t.runAsync(() => d.downloads.delete(d.downloads.downloads.first));
      Uint8List? after = Uint8List(0);
      await t.runAsync(() async {
        after = await d.downloads.savedCover('offline-doc');
      });
      expect(after, isNull);
    });
  });
}
