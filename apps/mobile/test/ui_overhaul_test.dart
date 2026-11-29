import 'dart:io';
import 'dart:typed_data';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:kotoba_companion/app.dart';
import 'package:kotoba_companion/app_info.dart';
import 'package:kotoba_companion/logic/library_view.dart';
import 'package:kotoba_companion/player/player_host.dart';
import 'package:kotoba_companion/player/player_screen.dart';
import 'package:kotoba_companion/player/player_store.dart';
import 'package:kotoba_companion/protocol/friendly_error.dart';
import 'package:kotoba_companion/protocol/models.dart';
import 'package:kotoba_companion/screens/book_screen.dart';
import 'package:kotoba_companion/screens/downloads_screen.dart';
import 'package:kotoba_companion/screens/home_shell.dart'
    show homeTab, kDownloadsTab;
import 'package:kotoba_companion/screens/settings_screen.dart';
import 'package:kotoba_companion/logic/download_text.dart';
import 'package:kotoba_companion/state/app_state.dart';
import 'package:kotoba_companion/state/chunk_downloader.dart';
import 'package:kotoba_companion/storage/chunk_store.dart';
import 'package:kotoba_companion/storage/download.dart';
import 'package:kotoba_companion/widgets/cover.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'history_test.dart' show doc;
import 'player_test.dart' show FakeBackend;
import 'widget_test.dart' show FakeApi, makeDeps;

class _Api extends FakeApi {
  _Api(this.docs, {this.exports = const []});
  final List<DocSummary> docs;
  final List<ExportItem> exports;
  SynthesisProgress? synth;
  @override
  Future<SynthesisProgress> synthesisProgress(
    String docId, {
    String? engineId,
    String? voiceId,
  }) async => synth ?? const SynthesisProgress(total: 10, ready: 10);
  @override
  Future<List<DocSummary>> listDocs() async => docs;
  @override
  Future<List<ExportItem>> listExports(String docId) async => exports;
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
}) async {
  t.view.physicalSize = const Size(1080, 2400);
  t.view.devicePixelRatio = 2.8125;
  addTearDown(t.view.reset);
  final base = await makeDeps(status);
  if (status == ConnStatus.connected) {
    base.app.api = _Api(docs, exports: exports);
  }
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

    // Books sit in a grid: reading order is row first, then column.
    double y(WidgetTester t, String title) {
      final p = t.getTopLeft(find.text(title).last);
      return p.dy * 1000 + p.dx;
    }

    testWidgets('search filters by title and clears', (t) async {
      final (d, _) = await deps(t, docs: docs);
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
      final (d, _) = await deps(t, docs: docs);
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

    testWidgets('Send a book is an app bar action, not a floating button', (
      t,
    ) async {
      final many = [
        for (var i = 0; i < 30; i++) doc('x$i', title: 'Book number $i'),
      ];
      final (d, _) = await deps(t, docs: many);
      await open(t, d);
      expect(find.byType(FloatingActionButton), findsNothing);
      final send = find.byKey(const Key('send-book'));
      expect(send, findsOneWidget);
      expect(
        find.descendant(of: find.byType(AppBar), matching: send),
        findsOneWidget,
      );
      expect(find.byTooltip('Send a book'), findsOneWidget);
    });

    testWidgets('Continue: downloaded book resumes playback directly', (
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
      );
      d.downloads.downloads.add(dl('b', 'm4b'));
      await open(t, d);
      await t.tap(find.byKey(const Key('continue-b')));
      await t.pump();
      await t.pump(const Duration(milliseconds: 500));
      await t.pump(const Duration(milliseconds: 500));
      expect(find.byType(PlayerScreen), findsOneWidget);
      expect(find.byType(BookScreen), findsNothing);
      expect(backend.playing, isTrue);
      await t.runAsync(() => d.player!.close());
      await t.pump(const Duration(seconds: 30));
    });

    testWidgets('Continue: not downloaded and offline says so, no spinner', (
      t,
    ) async {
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
        withPlayer: true,
      );
      await open(t, d);
      d.app.status = ConnStatus.searching;
      d.app.notifyListeners();
      await t.pump();
      await t.tap(find.byKey(const Key('continue-a')));
      await t.pump();
      await t.pump(const Duration(milliseconds: 300));
      expect(
        find.text('Not downloaded — connect to your computer to listen'),
        findsOneWidget,
      );
      expect(find.byType(PlayerScreen), findsNothing);
      expect(find.byType(CircularProgressIndicator), findsNothing);
      expect(d.player!.current, isNull);
      await t.runAsync(() => d.player!.close());
      await t.pump(const Duration(seconds: 30));
    });

    testWidgets('Continue: without a player it opens the book screen', (
      t,
    ) async {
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
      );
      await open(t, d);
      await t.tap(find.byKey(const Key('continue-a')));
      await t.pumpAndSettle();
      expect(find.byType(BookScreen), findsOneWidget);
    });

    testWidgets('tapping a book in All books opens the book screen', (t) async {
      final (d, _) = await deps(t, docs: docs);
      await open(t, d);
      await t.tap(find.text('Mango'));
      await t.pumpAndSettle();
      expect(find.byType(BookScreen), findsOneWidget);
    });
  });

  group('book screen', () {
    ExportItem ex(
      String id,
      String status, {
      String format = 'm4b',
      String created = '2026-11-10T00:00:00',
      bool present = true,
      String? message,
    }) => ExportItem(
      jobId: id,
      status: status,
      progress: status == 'done' ? 100 : 0,
      format: format,
      createdAt: created,
      message: message,
      filePresent: present,
    );

    Future<void> open(WidgetTester t, Deps d, DocSummary doc0) async {
      await t.pumpWidget(KotobaApp(deps: d));
      await t.pumpAndSettle();
      await t.tap(
        find.descendant(
          of: find.byType(NavigationBar),
          matching: find.text('Library'),
        ),
      );
      await t.pumpAndSettle();
      await t.tap(find.text(doc0.title).last);
      await t.pumpAndSettle();
    }

    testWidgets('downloaded: Play is the hero, progress is one line', (
      t,
    ) async {
      final book = doc(
        'a',
        title: 'Alpha',
        progress: .1,
        active: '2026-11-01T00:00:00Z',
      );
      final (d, _) = await deps(
        t,
        docs: [book],
        withPlayer: true,
        exports: [
          ex('e1', 'done', created: '2026-11-10T00:00:00'),
          ex('e2', 'cancelled', created: '2026-11-09T00:00:00'),
          ex('e3', 'cancelled', created: '2026-11-08T00:00:00'),
        ],
      );
      d.downloads.downloads.add(dl('a', 'm4b'));
      await open(t, d, book);
      expect(find.byKey(const Key('play-downloaded')), findsOneWidget);
      expect(find.byKey(const Key('listen-now')), findsNothing);
      expect(find.text('Play'), findsOneWidget);
      expect(find.byKey(const Key('progress-line')), findsOneWidget);
      expect(find.textContaining('On the desktop'), findsNothing);
      // Cancelled attempts and format jargon stay out of the way.
      expect(find.textContaining('cancel'), findsNothing);
      expect(find.textContaining('chunks'), findsNothing);
      expect(find.textContaining('EPUB'), findsNothing);
      expect(find.textContaining('xport'), findsNothing);
      expect(find.byKey(const Key('saved-m4b')), findsOneWidget);
      expect(find.byKey(const Key('download-offline')), findsNothing);
    });

    testWidgets('not downloaded: Listen now hero + one download action', (
      t,
    ) async {
      final book = doc('a', title: 'Alpha');
      final (d, _) = await deps(t, docs: [book], withPlayer: true);
      await open(t, d, book);
      expect(find.byKey(const Key('listen-now')), findsOneWidget);
      expect(find.text('Download for offline listening'), findsOneWidget);
      expect(find.byTooltip('Other formats'), findsOneWidget);
      expect(find.text('Create m4b export'), findsNothing);
      // The format choice is behind "Other format", in user terms.
      await t.tap(find.byKey(const Key('other-format')));
      await t.pumpAndSettle();
      expect(
        find.text('Save as audiobook file (M4B, with chapters)'),
        findsOneWidget,
      );
      expect(find.text('Save as MP3'), findsOneWidget);
    });

    testWidgets('saving parts: progress text on the book and Downloads screens', (
      t,
    ) async {
      final book = doc('a', title: 'Alpha');
      final (d, _) = await deps(t, docs: [book], withPlayer: true);
      final dir = Directory.systemTemp.createTempSync('kotoba_parts');
      addTearDown(() => dir.deleteSync(recursive: true));
      final b = BookDownloader(
        docId: 'a',
        title: 'Alpha',
        store: ChunkStore(dir),
        api: () => null, // never reaches the desktop in this test
      );
      b.progress = const ChunkProgress(
        saved: 1240,
        total: 5510,
        bytes: 210 * 1024 * 1024,
        preparing: 3100,
      );
      b.status = BookDownloadStatus.waiting;
      d.downloads.books['a'] = b;
      const text =
          'Saved 1,240 of 5,510 parts · 210 MB · computer is still preparing 3,100 parts';
      await open(t, d, book);
      expect(find.byKey(const Key('parts-text')), findsOneWidget);
      expect(find.text(text), findsOneWidget);
      // Part of the book is on the phone: Play (not Listen now), no export.
      expect(find.byKey(const Key('play-saved-parts')), findsOneWidget);
      expect(find.byKey(const Key('listen-now')), findsNothing);
      expect(find.byKey(const Key('download-offline')), findsNothing);
      expect(d.downloads.totalBytes, 210 * 1024 * 1024);

      await t.pageBack();
      await t.pumpAndSettle();
      await t.pumpWidget(KotobaApp(deps: d));
      await t.pumpAndSettle();
      homeTab.value = kDownloadsTab;
      await t.pumpAndSettle();
      expect(find.byKey(const Key('parts-text-a')), findsOneWidget);
      expect(find.text(text), findsOneWidget);
      expect(find.byKey(const Key('play-parts-a')), findsOneWidget);
      b.dispose();
      d.downloads.books.clear();
    });

    testWidgets('partly synthesized: readiness in words, one bar only', (
      t,
    ) async {
      final book = doc('a', title: 'Alpha');
      final (d, _) = await deps(t, docs: [book], withPlayer: true);
      (d.app.api! as _Api).synth = const SynthesisProgress(
        total: 100,
        ready: 2,
      );
      await open(t, d, book);
      await t.pump(const Duration(milliseconds: 100));
      final note = t.widget<Text>(find.byKey(const Key('ready-text')));
      expect(note.data, startsWith('Audio 2% ready'));
      expect(find.byKey(const Key('ready-bar')), findsNothing);
      // Only the reading-progress bar remains.
      expect(find.byType(LinearProgressIndicator), findsOneWidget);
    });

    testWidgets('fully synthesized: no readiness bar or percentage', (t) async {
      final book = doc('a', title: 'Alpha');
      final (d, _) = await deps(t, docs: [book], withPlayer: true);
      await open(t, d, book);
      await t.pump(const Duration(milliseconds: 100));
      expect(find.byKey(const Key('ready-bar')), findsNothing);
      expect(
        t.widget<Text>(find.byKey(const Key('ready-text'))).data,
        'Streams from your computer.',
      );
    });

    testWidgets('disconnected: Listen now is disabled with the reason', (
      t,
    ) async {
      final book = doc('a', title: 'Alpha');
      final (d, _) = await deps(t, docs: [book], withPlayer: true);
      await t.pumpWidget(KotobaApp(deps: d));
      await t.pumpAndSettle();
      await t.tap(
        find.descendant(
          of: find.byType(NavigationBar),
          matching: find.text('Library'),
        ),
      );
      await t.pumpAndSettle();
      await t.tap(find.text('Alpha').last);
      await t.pumpAndSettle();
      d.app.status = ConnStatus.searching;
      d.app.notifyListeners();
      await t.pumpAndSettle();
      final btn = t.widget<FilledButton>(find.byKey(const Key('listen-now')));
      expect(btn.onPressed, isNull);
      expect(find.textContaining('Connect to your computer'), findsOneWidget);
    });

    testWidgets('only a failed newest attempt shows, with Try again', (
      t,
    ) async {
      final book = doc('a', title: 'Alpha');
      final (d, _) = await deps(
        t,
        docs: [book],
        withPlayer: true,
        exports: [
          ex('e1', 'failed', message: 'ffmpeg exploded'),
          ex('e0', 'cancelled', created: '2026-11-01T00:00:00'),
        ],
      );
      await open(t, d, book);
      expect(find.byKey(const Key('last-attempt-failed')), findsOneWidget);
      expect(find.textContaining('ffmpeg'), findsNothing);
      expect(find.text('Try again'), findsOneWidget);
    });

    testWidgets('an older failure is hidden once a newer attempt exists', (
      t,
    ) async {
      final book = doc('a', title: 'Alpha');
      final (d, _) = await deps(
        t,
        docs: [book],
        withPlayer: true,
        exports: [
          ex('e1', 'done', created: '2026-11-11T00:00:00'),
          ex('e0', 'failed', created: '2026-11-01T00:00:00'),
        ],
      );
      await open(t, d, book);
      expect(find.byKey(const Key('last-attempt-failed')), findsNothing);
    });

    testWidgets('mini player stays visible on the book screen', (t) async {
      final book = doc('a', title: 'Alpha');
      final (d, _) = await deps(t, docs: [book], withPlayer: true);
      d.downloads.downloads.add(dl('a', 'm4b'));
      await open(t, d, book);
      expect(find.byKey(const Key('mini-player')), findsNothing);
      await d.player!.open(d.downloads.downloads.first);
      await t.pump();
      await t.pump();
      expect(find.byType(BookScreen), findsOneWidget);
      expect(find.byKey(const Key('mini-player')), findsOneWidget);
    });

    testWidgets('the playing book shows Pause/Resume, not Listen now', (
      t,
    ) async {
      final book = doc('a', title: 'Alpha');
      final (d, _) = await deps(t, docs: [book], withPlayer: true);
      d.downloads.downloads.add(dl('a', 'm4b'));
      await open(t, d, book);
      expect(find.byKey(const Key('play-downloaded')), findsOneWidget);
      await d.player!.open(d.downloads.downloads.first);
      await t.pump();
      await t.pump();
      expect(find.byKey(const Key('play-downloaded')), findsNothing);
      expect(find.byKey(const Key('listen-now')), findsNothing);
      expect(find.byKey(const Key('toggle-play')), findsOneWidget);
      expect(
        find.descendant(
          of: find.byKey(const Key('progress-block')),
          matching: find.text('Not started'),
        ),
        findsNothing,
      );
      expect(
        find.descendant(
          of: find.byKey(const Key('progress-block')),
          matching: find.byType(LinearProgressIndicator),
        ),
        findsOneWidget,
      );
    });

    testWidgets('missing cover: title typeset on the placeholder', (t) async {
      final book = doc('a', title: 'Alpha');
      final (d, _) = await deps(t, docs: [book], withPlayer: true);
      await open(t, d, book);
      expect(find.byKey(const Key('cover-placeholder-title')), findsOneWidget);
    });
  });

  group('downloads screen', () {
    testWidgets('formats of one book share a row; storage total on top', (
      t,
    ) async {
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
      expect(find.byKey(const Key('chip-m4b')), findsNWidgets(2));
      expect(find.byKey(const Key('chip-mp3')), findsOneWidget);
      expect(find.text('Audiobook · 5.0 MB'), findsOneWidget);
      expect(find.byKey(const Key('storage-total')), findsOneWidget);
      expect(find.text('2 books · 8.0 MB'), findsOneWidget);
      expect(find.text('Not started'), findsNWidgets(2));
      // No delete button next to Play: it is behind the overflow menu.
      expect(find.byTooltip('Delete'), findsNothing);
      await t.tap(find.byKey(const Key('more-a')));
      await t.pumpAndSettle();
      expect(find.byKey(const Key('delete-m4b')), findsOneWidget);
      expect(find.byKey(const Key('delete-mp3')), findsOneWidget);
      await t.tap(find.byKey(const Key('delete-mp3')));
      await t.pumpAndSettle();
      expect(find.text('Delete from this phone?'), findsOneWidget); // confirm
    });
  });

  group('settings screen', () {
    testWidgets('fingerprint lives under Advanced; no Reconnect while '
        'connected; version and storage shown', (t) async {
      final (d, _) = await deps(t);
      d.downloads.downloads.add(dl('a', 'm4b', size: 3 * 1024 * 1024));
      await t.pumpWidget(KotobaApp(deps: d));
      await t.pumpAndSettle();
      await t.tap(find.text('Settings').last);
      await t.pumpAndSettle();
      expect(find.byType(SettingsScreen), findsOneWidget);
      expect(find.byKey(const Key('reconnect')), findsNothing);
      expect(find.byKey(const Key('fingerprint')), findsNothing);
      await t.scrollUntilVisible(find.text('1 book · 3.0 MB'), 200);
      expect(find.text('1 book · 3.0 MB'), findsOneWidget);
      await t.scrollUntilVisible(find.text('Version $appVersion'), 200);
      expect(find.text('Version $appVersion'), findsOneWidget);
      await t.tap(find.byKey(const Key('advanced')));
      await t.pumpAndSettle();
      expect(find.byKey(const Key('fingerprint')), findsOneWidget);
      expect(find.text('ab'), findsOneWidget);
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
