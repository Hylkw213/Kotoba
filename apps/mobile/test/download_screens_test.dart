import 'dart:io';
import 'dart:typed_data';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:kotoba_companion/app.dart';
import 'package:kotoba_companion/deps.dart';
import 'package:kotoba_companion/logic/download_text.dart';
import 'package:kotoba_companion/player/book_actions.dart';
import 'package:kotoba_companion/player/player_host.dart';
import 'package:kotoba_companion/player/player_store.dart';
import 'package:kotoba_companion/protocol/models.dart';
import 'package:kotoba_companion/state/app_state.dart';
import 'package:kotoba_companion/state/chunk_downloader.dart';
import 'package:kotoba_companion/state/download_manager.dart';
import 'package:kotoba_companion/state/export_tracker.dart';
import 'package:kotoba_companion/state/home_tab.dart';
import 'package:kotoba_companion/storage/chunk_store.dart';
import 'package:kotoba_companion/storage/download.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'chunk_download_test.dart' show FakeDesktop, ch, until;
import 'history_test.dart' show doc;
import 'stream_test.dart' show FakeStreamBackend;
import 'ui_overhaul_test.dart' show deps, dl;

/// What Downloads, the Library and the player say about the books on their
/// way to this phone, state by state.
void main() {
  setUp(() => homeTab.value = kLibraryTab);

  /// [d] with a player that also opens books saved in parts.
  Future<Deps> streaming(Deps d) async {
    final host = PlayerHost(
      app: d.app,
      store: PlayerStore(await SharedPreferences.getInstance()),
      streamBackendFactory: (_) => FakeStreamBackend(),
      chunkStore: d.downloads.chunkStore,
    );
    return Deps(
      app: d.app,
      downloads: d.downloads,
      uploads: d.uploads,
      tracker: d.tracker,
      player: host,
      child: const SizedBox(),
    );
  }

  BookDownloader book(
    WidgetTester t,
    Deps d,
    String id,
    BookDownloadStatus st, {
    int saved = 91,
    int total = 200,
    int preparing = 0,
    bool prepare = true,
  }) {
    final dir = Directory.systemTemp.createTempSync('kotoba-screens');
    addTearDown(() => dir.deleteSync(recursive: true));
    final b =
        BookDownloader(
            docId: id,
            title: 'Title $id',
            store: ChunkStore(dir),
            api: () => null,
            prepare: prepare,
          )
          ..status = st
          ..progress = ChunkProgress(
            saved: saved,
            total: total,
            bytes: 3 * 1024 * 1024,
            preparing: preparing,
          );
    d.downloads.books[id] = b;
    addTearDown(b.dispose);
    return b;
  }

  ActiveDownload file(Deps d, String docId, {String id = 'x1'}) =>
      d.downloads.active[id] = ActiveDownload(id, docId, 'Title $docId', 'm4b')
        ..done = 456
        ..total = 1000;

  TrackedExport export(
    Deps d,
    String docId, {
    String id = 'x1',
    String status = 'running',
  }) {
    final e = TrackedExport(
      jobId: id,
      docId: docId,
      title: 'Title $docId',
      format: 'm4b',
      startedAt: DateTime(2026, 12),
      status: status,
      progress: 42,
      stage: 'synthesizing',
    );
    d.tracker.exports.add(e);
    return e;
  }

  Future<void> show(WidgetTester t, Deps d, int tab) async {
    await t.pumpWidget(KotobaApp(deps: d));
    homeTab.value = tab;
    for (var i = 0; i < 4; i++) {
      await t.pump(const Duration(milliseconds: 100));
    }
  }

  Future<void> settle(WidgetTester t) async {
    for (var i = 0; i < 6; i++) {
      await t.pump(const Duration(milliseconds: 100));
    }
  }

  /// Real file work, and the screen after each step of it.
  Future<void> work(WidgetTester t) async {
    for (var i = 0; i < 25; i++) {
      await t.runAsync(
        () => Future<void>.delayed(const Duration(milliseconds: 10)),
      );
      await t.pump(const Duration(milliseconds: 20));
    }
  }

  Future<void> end(WidgetTester t, Deps d) async {
    d.tracker.dispose();
    d.downloads.active.clear();
    d.downloads.books.clear();
    await t.runAsync(() async => d.player?.close());
    await t.pumpWidget(const SizedBox());
    await t.pump(const Duration(seconds: 30));
  }

  for (final (size, scale) in const [
    (Size(740, 360), 1.0),
    (Size(360, 640), 2.0),
  ]) {
    testWidgets('with nothing in it, its button is in reach at $size, text '
        'x$scale', (t) async {
      final (d, _) = await deps(t, docs: [doc('a')]);
      t.view
        ..devicePixelRatio = 1
        ..physicalSize = size;
      t.platformDispatcher.textScaleFactorTestValue = scale;
      addTearDown(t.platformDispatcher.clearTextScaleFactorTestValue);
      await show(t, d, kDownloadsTab);
      expect(t.takeException(), isNull); // no overflow
      final button = find.text('Get books from your computer');
      await t.ensureVisible(button);
      await t.pump();
      expect(button.hitTestable(), findsOneWidget);
      await end(t, d);
    });
  }

  testWidgets('out of reach, nothing says it is downloading', (t) async {
    final (d, _) = await deps(
      t,
      status: ConnStatus.searching,
      docs: [doc('a'), doc('b'), doc('c')],
      onPhone: ['a', 'b', 'c'],
    );
    file(d, 'a');
    book(t, d, 'b', BookDownloadStatus.offline);
    export(d, 'c', id: 'x2');
    await show(t, d, kLibraryTab);
    expect(find.textContaining('Downloading'), findsNothing);
    expect(find.textContaining('Making a file'), findsNothing);
    expect(find.text('Waiting for your computer'), findsNWidgets(3));
    await show(t, d, kDownloadsTab);
    expect(find.textContaining('Downloading'), findsNothing);
    expect(find.textContaining('Generating'), findsNothing);
    expect(find.text('Waiting to download'), findsOneWidget);
    await end(t, d);
  });

  testWidgets('a file that is made but failed to come in shows once, and '
      'Dismiss is for good', (t) async {
    final (d, _) = await deps(t, docs: [doc('a')]);
    file(d, 'a')
      ..status = ActiveStatus.failed
      ..error = DownloadManager.downloadStoppedText;
    export(d, 'a', status: 'done');
    await show(t, d, kDownloadsTab);
    expect(find.text('Title a'), findsOneWidget);
    expect(find.text('Retry'), findsOneWidget);
    expect(find.text('Downloading'), findsNothing); // it stopped
    await t.tap(find.text('Dismiss'));
    await settle(t);
    expect(find.text('Title a'), findsNothing);
    expect(d.tracker.exports, isEmpty); // else it starts again by itself
    await end(t, d);
  });

  testWidgets('a file the computer no longer has offers no Retry', (t) async {
    final (d, _) = await deps(t, docs: [doc('a')], onPhone: ['a']);
    file(d, 'a')
      ..status = ActiveStatus.failed
      ..gone = true
      ..error = DownloadManager.removedFromComputerText;
    await show(t, d, kDownloadsTab);
    expect(find.text('Retry'), findsNothing);
    expect(find.text('Dismiss'), findsOneWidget);
    homeTab.value = kLibraryTab;
    await settle(t);
    await t.tap(find.byKey(const Key('book-more-a')));
    await settle(t);
    expect(find.byKey(const Key('phone-book-retryFile')), findsNothing);
    await t.tap(find.byKey(const Key('phone-book-dismissFile')));
    await settle(t);
    expect(d.downloads.active, isEmpty);
    await end(t, d);
  });

  testWidgets('the same percentage in the Library and in Downloads', (t) async {
    final (d, _) = await deps(t, docs: [doc('a')], onPhone: ['a']);
    file(d, 'a'); // 45.6%
    await show(t, d, kLibraryTab);
    expect(find.text('Downloading 45%'), findsOneWidget);
    homeTab.value = kDownloadsTab;
    await settle(t);
    expect(find.text('45%'), findsOneWidget);
    await end(t, d);
  });

  testWidgets('a failed chapter file does not hide the one coming in', (
    t,
  ) async {
    final (d, _) = await deps(t, docs: [doc('a')], onPhone: ['a']);
    file(d, 'a', id: 'old').status = ActiveStatus.failed;
    file(d, 'a', id: 'new');
    await show(t, d, kLibraryTab);
    expect(find.text('Downloading 45%'), findsOneWidget);
    await end(t, d);
  });

  testWidgets('a book without a voice says what it waits for', (t) async {
    final (d, _) = await deps(t, docs: [doc('a')]);
    const why = 'This book has no voice selected yet. Pick one.';
    book(t, d, 'a', BookDownloadStatus.waiting, total: 0, saved: 0).error = why;
    await show(t, d, kDownloadsTab);
    expect(find.text(why), findsOneWidget);
    await end(t, d);
  });

  testWidgets('a complete book with holes says so', (t) async {
    final (d, _) = await deps(t, docs: [doc('a')]);
    book(t, d, 'a', BookDownloadStatus.complete).failedParts = 3;
    await show(t, d, kDownloadsTab);
    expect(find.textContaining('some parts could not be made'), findsOneWidget);
    await end(t, d);
  });

  testWidgets('deleting the copy that is open closes the player, says so, '
      'and knows the computer has no other', (t) async {
    final (d, _) = await deps(t, docs: [doc('b')], withPlayer: true);
    d.downloads.downloads
      ..add(dl('a', 'm4b'))
      ..add(dl('b', 'm4b'));
    await t.runAsync(() => d.player!.open(dl('a', 'm4b')));
    await show(t, d, kDownloadsTab);
    Future<void> delete(String id) async {
      await t.tap(find.byKey(Key('more-$id')));
      await settle(t);
      await t.tap(find.byKey(const Key('delete-m4b')));
      await settle(t);
    }

    await delete('b');
    expect(find.textContaining('It stays on your computer'), findsOneWidget);
    await t.tap(find.text('Delete'));
    await work(t);
    expect(find.text('Deleted from this phone'), findsOneWidget);
    expect(d.player!.current, isNotNull); // another book

    await delete('a');
    expect(find.textContaining('no longer on your computer'), findsOneWidget);
    await t.tap(find.text('Delete'));
    await work(t);
    expect(d.player!.current, isNull);
    expect(d.downloads.downloads, isEmpty);
    await end(t, d);
  });

  testWidgets('a book that came in while its menu was open is not paused', (
    t,
  ) async {
    final (d, _) = await deps(t, docs: [doc('a')], onPhone: ['a']);
    final b = book(t, d, 'a', BookDownloadStatus.transferring);
    await show(t, d, kLibraryTab);
    await t.tap(find.byKey(const Key('book-more-a')));
    await settle(t);
    b.status = BookDownloadStatus.complete;
    await t.tap(find.byKey(const Key('phone-book-pause')));
    await settle(t);
    // Paused, it would never get a new voice or text.
    expect(d.downloads.isPaused('a'), isFalse);
    expect(find.text('It is all on this phone already'), findsOneWidget);
    await end(t, d);
  });

  testWidgets('pausing and resuming from the Library say what happens', (
    t,
  ) async {
    final (d, _) = await deps(
      t,
      status: ConnStatus.searching,
      docs: [doc('a')],
      onPhone: ['a'],
    );
    book(t, d, 'a', BookDownloadStatus.offline);
    await show(t, d, kLibraryTab);
    await t.tap(find.byKey(const Key('book-more-a')));
    await settle(t);
    await t.tap(find.byKey(const Key('phone-book-pause')));
    await settle(t);
    expect(find.text('Download paused'), findsWidgets);
    await t.tap(find.byKey(const Key('book-more-a')));
    await settle(t);
    await t.tap(find.byKey(const Key('phone-book-resume')));
    await settle(t);
    expect(
      find.text('It goes on when your computer is in reach'),
      findsOneWidget,
    );
    d.downloads.books['a']!.pause();
    await end(t, d);
  });

  testWidgets(
    'a book taken from the computer\'s queue comes with its details',
    (t) async {
      final a = DocSummary.fromJson({
        ...doc('a').toJson(),
        'author': 'Ann Author',
      });
      final (d, _) = await deps(t, docs: [a]);
      (d.app.api! as dynamic).queue = const DesktopQueue(
        items: [
          DesktopQueueItem(
            docId: 'a',
            title: 'Title a',
            position: 0,
            state: 'queued',
            total: 10,
            ready: 0,
          ),
        ],
      );
      await show(t, d, kDownloadsTab);
      await t.tap(find.byKey(const Key('download-a')));
      await t.pump();
      expect(d.downloads.library.doc('a')?.author, 'Ann Author');
      d.downloads.books.remove('a')!.dispose();
      await end(t, d);
    },
  );

  testWidgets('the player\'s menu says how the download stands', (t) async {
    final (base, _) = await deps(t, docs: [doc('a')], onPhone: ['a']);
    final d = await streaming(base);
    final b = book(t, d, 'a', BookDownloadStatus.transferring);
    await show(t, d, kLibraryTab);
    final c = (await t.runAsync(() => d.player!.openStream(doc('a'))))!;
    // The Library's own place in the app has the Deps above it.
    final at = t.element(find.byType(NavigationBar));
    List<String> labels() => [
      for (final a in bookActionsFor(at, c)) bookActionLabel(a),
    ];
    expect(labels(), contains('Downloading — see Downloads'));
    b.status = BookDownloadStatus.offline;
    expect(labels(), contains('Download on hold — see Downloads'));
    await t.runAsync(() => d.downloads.pauseBook('a'));
    expect(labels(), contains('Download paused — see Downloads'));
    // Sent with what there was: the rest can be asked for.
    b.prepare = false;
    expect(labels(), contains('Download to this phone'));
    await end(t, d);
  });

  testWidgets('the Downloads tab has its dot while a book comes in', (t) async {
    final (d, _) = await deps(t, docs: [doc('a')], onPhone: ['a']);
    final b = book(t, d, 'a', BookDownloadStatus.transferring);
    await show(t, d, kLibraryTab);
    bool dot() => t
        .widget<Badge>(find.byKey(const Key('downloads-badge')).first)
        .isLabelVisible;
    expect(dot(), isTrue);
    b.status = BookDownloadStatus.complete;
    await show(t, d, kLibraryTab);
    d.downloads.notifyListeners();
    await t.pump();
    expect(dot(), isFalse);
    await end(t, d);
  });

  testWidgets('the delete menu and its question fit a small screen with a '
      'large font and a long title', (t) async {
    final (d, _) = await deps(t, docs: [doc('a')]);
    t.view.physicalSize = const Size(320, 568);
    t.view.devicePixelRatio = 1;
    t.platformDispatcher.textScaleFactorTestValue = 2;
    addTearDown(t.platformDispatcher.clearAllTestValues);
    final long = 'A very long title that goes on ' * 12;
    for (final (id, format) in [('1', 'm4b'), ('2', 'm4b'), ('3', 'mp3')]) {
      d.downloads.downloads.add(
        Download.fromJson({
          ...dl('a', format, exportId: id).toJson(),
          'doc_title': long,
        }),
      );
    }
    await show(t, d, kDownloadsTab);
    await t.tap(find.byKey(const Key('more-a')));
    await settle(t);
    expect(t.takeException(), isNull);
    await t.scrollUntilVisible(
      find.byKey(const Key('delete-mp3')),
      50,
      scrollable: find.byType(Scrollable).last,
    );
    await t.ensureVisible(find.byKey(const Key('delete-mp3')));
    await settle(t);
    await t.tap(find.byKey(const Key('delete-mp3')));
    await settle(t);
    expect(t.takeException(), isNull);
    expect(find.text('Delete').hitTestable(), findsOneWidget);
    await end(t, d);
  });

  testWidgets('what is saved still plays while the computer reads the book '
      'again', (t) async {
    final (base, _) = await deps(
      t,
      docs: [doc('a', status: 'extracting')],
      onPhone: ['a'],
    );
    final d = await streaming(base);
    book(t, d, 'a', BookDownloadStatus.complete, saved: 200);
    await show(t, d, kLibraryTab);
    await t.tap(find.text(doc('a').title).last);
    await settle(t);
    expect(find.byKey(const Key('cannot-play')), findsNothing);
    expect(d.player!.current?.download.docId, 'a');
    await end(t, d);
  });

  testWidgets('a new version that waited for the player shows its own size '
      'and length once it is in place', (t) async {
    final (d, _) = await deps(t, withPlayer: true);
    final store = d.downloads.chunkStore;
    final desk = FakeDesktop(
      [for (var i = 0; i < 60; i++) ch(i)],
      ready: {for (var i = 0; i < 60; i++) i},
    )..textVersion = 1;
    late BookDownloader b;
    late void Function() closePlayer;
    await t.runAsync(() async {
      b = BookDownloader(
        docId: 'a',
        title: 'Title a',
        store: store,
        api: () => desk,
        poll: const Duration(milliseconds: 20),
      )..start();
      await until(() => b.isComplete);
      d.downloads.books['a'] = b;
      await b.readManifest();
    });
    addTearDown(b.dispose);
    String row() => t
        .widget<Text>(
          find.descendant(
            of: find.byKey(const Key('book-a')),
            matching: find.byKey(const Key('left-off-subtitle')),
          ),
        )
        .data!;

    await show(t, d, kDownloadsTab);
    await work(t);
    expect(row(), startsWith('3 m')); // 60 parts of 2.5 s
    final before = b.bytesOnPhone;
    await t.runAsync(() async {
      closePlayer = store.hold('a'); // open in the player
      desk
        ..textVersion = 2
        ..chunks.removeRange(20, 60)
        ..chunks[0] = StreamChunk(
          id: ch(0).id,
          index: 0,
          sentenceIds: const ['n0'],
          textLength: 9,
        )
        ..ready.removeWhere((i) => i >= 20);
      await b.textOnComputer(await desk.getDoc('a'));
      await until(() => b.newVoiceReady);
    });
    await show(t, d, kDownloadsTab);
    await work(t);
    expect(row(), startsWith('3 m')); // the old one still plays
    await t.runAsync(() async {
      closePlayer();
      await until(() => !b.newVoiceReady);
    });
    await work(t);
    expect(b.bytesOnPhone, lessThan(before));
    expect(row(), startsWith('1 m')); // 20 parts
    expect(row(), endsWith(formatBytes(b.bytesOnPhone)));
    await end(t, d);
  });

  test('after a restart, how far the computer is isn\'t made up', () async {
    final tmp = Directory.systemTemp.createTempSync('kotoba-known');
    addTearDown(() => tmp.deleteSync(recursive: true));
    final store = ChunkStore(tmp);
    final chunks = [for (var i = 0; i < 4; i++) ch(i)];
    await store.writeManifest(
      BookManifest(
        docId: 'a',
        title: 'A',
        engineId: 'kokoro',
        voiceId: 'af',
        chunks: chunks,
      ),
    );
    await store.saveChunk(
      'a',
      ch(0).id,
      opus: Uint8List.fromList([1, 1]),
      durationS: 2,
    );
    final desk = FakeDesktop(chunks, ready: {0, 1, 2});
    BookDownloader make() => BookDownloader(
      docId: 'a',
      title: 'A',
      store: store,
      api: () => desk,
      poll: const Duration(milliseconds: 20),
    );
    final b = make();
    await b.restorePaused();
    expect(b.shown.saved, 1);
    expect(chunkProgressText(b.shown), isNot(contains('your computer')));
    b.resume();
    await until(() => b.shown.saved == 3);
    expect(chunkProgressText(b.shown), contains('your computer is 75% done'));
    await b.stop();
  });

  test('100% is only said of what is done', () {
    const p = ChunkProgress(saved: 1, total: 1000, bytes: 0, preparing: 1);
    expect(chunkProgressText(p), contains('99% done'));
  });
}
