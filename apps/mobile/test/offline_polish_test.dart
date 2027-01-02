// The offline audit's fixes: listening on the phone counts in the Library,
// controls that need the computer step aside, wording says what is known,
// 48dp touch areas on every platform.
import 'dart:convert';
import 'dart:io';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:kotoba_companion/app.dart';
import 'package:kotoba_companion/logic/download_text.dart';
import 'package:kotoba_companion/logic/history.dart';
import 'package:kotoba_companion/logic/library_cache.dart';
import 'package:kotoba_companion/logic/library_view.dart';
import 'package:kotoba_companion/player/logic/stream_plan.dart';
import 'package:kotoba_companion/protocol/models.dart';
import 'package:kotoba_companion/state/app_state.dart';
import 'package:kotoba_companion/storage/download.dart';
import 'package:kotoba_companion/theme/kotoba_theme.dart';

import 'ui_overhaul_test.dart' show deps, dl;
import 'widget_test.dart' show makeDeps, showComputer;

const _book = DocSummary(
  id: 'a',
  title: 'Alpha',
  filename: 'alpha.epub',
  format: 'epub',
  status: 'ready',
  hasCover: true,
);

Future<void> openLibrary(
  WidgetTester t,
  Deps d, {
  String tab = 'Library',
}) async {
  await t.pumpWidget(KotobaApp(deps: d));
  await t.pumpAndSettle();
  if (tab == 'Computer') {
    await showComputer(t);
  } else {
    await t.tap(
      find.descendant(of: find.byType(NavigationBar), matching: find.text(tab)),
    );
    await t.pumpAndSettle();
  }
}

void main() {
  group('listening on the phone', () {
    test('a book started on the phone reads as started', () {
      final d = _book.withPhoneListening();
      expect(d.startedOnPhone, isTrue);
      expect(_book.startedOnPhone, isFalse);
      expect(shortProgress(_book), 'Not started');
      expect(shortProgress(d), 'In progress');
      expect(progressText(d), 'In progress');
      expect(inShelf(d, shelfInProgress), isTrue);
      expect(inShelf(d, shelfNotStarted), isFalse);
      // Nothing the desktop's position logic reads is touched.
      expect(d.positionSentenceId, isNull);
      expect(d.resumeSentenceId, isNull);
    });

    test('nothing else about the book changes, such as learning', () {
      final doc = DocSummary.fromJson({
        'id': 'a',
        'title': 'Alpha',
        'filename': 'alpha.epub',
        'status': 'ready',
        'has_cover': true,
        'author': 'Ann',
        'series': 'Greek',
        'series_index': 2,
        'total_words': 900,
        'speed': 1.25,
        'language': 'fr',
        'learning': true,
        'audio_mode': 'full',
        'prepared_at': '2026-11-14T08:00:00Z',
        'text_version': 3,
        'skips': 'skip_tables',
        'reading_progress': .1,
      });
      final d = doc.withPhoneListening(progress: .5);
      expect(d.toJson(), {...doc.toJson(), 'reading_progress': .5});
      expect(inShelf(d, shelfLearning), isTrue);
    });

    testWidgets('offline Library: caption, shelf and Continue', (t) async {
      final (d, _) = await deps(
        t,
        status: ConnStatus.searching,
        withPlayer: true,
      );
      await d.app.desktopStore.saveCachedLibrary(encodeLibraryCache([_book]));
      d.downloads.downloads.add(dl('a', 'm4b'));
      await t.runAsync(() => d.downloads.library.add(_book));
      await d.player!.store.savePosition('a-m4b', 277000, DateTime.now());
      await openLibrary(t, d);
      expect(find.text('Not started'), findsNothing);
      expect(find.text('In progress'), findsWidgets);
      expect(find.byKey(const Key('continue-a')), findsOneWidget);
      expect(find.text('In progress  1'), findsOneWidget);
      await t.runAsync(() => d.player!.close());
    });
  });

  testWidgets('offline: the percentage comes from the phone', (t) async {
    final (d, _) = await deps(
      t,
      status: ConnStatus.searching,
      withPlayer: true,
    );
    await d.app.desktopStore.saveCachedLibrary(encodeLibraryCache([_book]));
    final dir = await t.runAsync(() => Directory.systemTemp.createTemp('tl'));
    addTearDown(() => dir!.delete(recursive: true));
    // A 100 s book listened to 25 s in.
    final tl = File('${dir!.path}/timeline.json');
    await t.runAsync(
      () => tl.writeAsString(
        jsonEncode({
          'duration_ms': 100000,
          'chapters': [],
          'segments': [
            {
              'chunk_id': 'c1',
              'sentence_id': 's1',
              'start_ms': 0,
              'end_ms': 100000,
            },
          ],
        }),
      ),
    );
    d.downloads.downloads.add(
      Download(
        exportId: 'phone-pct-m4b', // its own: timeline maps are cached by id
        docId: 'a',
        docTitle: 'Alpha',
        format: 'm4b',
        filename: 'a.m4b',
        path: '${dir.path}/a.m4b',
        sizeBytes: 1,
        downloadedAt: DateTime(2026),
        timelinePath: tl.path,
      ),
    );
    await t.runAsync(() => d.downloads.library.add(_book));
    await d.player!.store.savePosition('phone-pct-m4b', 25000, DateTime.now());
    await openLibrary(t, d);
    for (var i = 0; i < 250 && find.text('25% read').evaluate().isEmpty; i++) {
      await t.runAsync(
        () => Future<void>.delayed(const Duration(milliseconds: 20)),
      );
      await t.pump();
    }
    expect(find.byKey(const Key('continue-read-a')), findsOneWidget);
    // Under the Continue cover and in the grid, the same words.
    expect(find.text('25% read'), findsNWidgets(2));
    await t.runAsync(() => d.player!.close());
  });

  // The phone voice saves the start of the sentence, which in a short book
  // is far from the end.
  for (final (name, online, shows) in [
    (
      'offline, a book heard to its last sentence is Finished',
      false,
      'Finished',
    ),
    (
      'online, the computer says how far its own place is (marked as not '
          'finished there)',
      true,
      '98% read',
    ),
  ]) {
    testWidgets(name, (t) async {
      final now = DateTime.now();
      final doc = !online
          ? _book
          : DocSummary.fromJson({
              ..._book.toJson(),
              'position_sentence_id': 'b2:s1',
              'reading_progress': .98,
              'last_active_at': now
                  .subtract(const Duration(seconds: 3))
                  .toUtc()
                  .toIso8601String(),
            });
      final (d, _) = await deps(
        t,
        docs: [doc],
        status: online ? ConnStatus.connected : ConnStatus.searching,
        withPlayer: true,
      );
      await d.app.desktopStore.saveCachedLibrary(encodeLibraryCache([doc]));
      final dir = await t.runAsync(() => Directory.systemTemp.createTemp('tl'));
      addTearDown(() => dir!.delete(recursive: true));
      final tl = File('${dir!.path}/timeline.json');
      await t.runAsync(
        () => tl.writeAsString(
          jsonEncode({
            'duration_ms': 100000,
            'chapters': [],
            'segments': [
              for (final (i, ids) in [
                ['b1:s0', 'b1:s1'],
                ['b2:s0', 'b2:s1'],
              ].indexed)
                {
                  'chunk_id': 'c$i',
                  'sentence_id': ids.first,
                  'sentence_ids': ids,
                  'start_ms': i * 50000,
                  'end_ms': (i + 1) * 50000,
                },
            ],
          }),
        ),
      );
      final id = 'phone-end-$online';
      d.downloads.downloads.add(
        Download(
          exportId: id,
          docId: 'a',
          docTitle: 'Alpha',
          format: 'm4b',
          filename: 'a.m4b',
          path: '${dir.path}/a.m4b',
          sizeBytes: 1,
          downloadedAt: DateTime(2026),
          timelinePath: tl.path,
        ),
      );
      await t.runAsync(() => d.downloads.library.add(doc));
      await d.player!.store.savePosition(id, 92000, now, sentenceId: 'b2:s1');
      await openLibrary(t, d);
      for (var i = 0; i < 20; i++) {
        await t.runAsync(
          () => Future<void>.delayed(const Duration(milliseconds: 20)),
        );
        await t.pump();
      }
      expect(
        t.widget<Text>(find.byKey(const Key('continue-read-a'))).data,
        shows,
      );
      await t.runAsync(() => d.player!.close());
    });
  }

  group('offline controls', () {
    testWidgets('no Select offline; it is back online', (t) async {
      final (d, _) = await deps(t, docs: [_book], withPlayer: true);
      await openLibrary(t, d, tab: 'Computer');
      expect(find.byKey(const Key('select-button')), findsOneWidget);
      d.app.status = ConnStatus.searching;
      d.app.notifyListeners();
      await t.pumpAndSettle();
      expect(find.byKey(const Key('select-button')), findsNothing);
      await t.runAsync(() => d.player!.close());
    });

    testWidgets('offline search miss says "on this phone"', (t) async {
      final d = await makeDeps(ConnStatus.searching);
      t.view.physicalSize = const Size(1080, 2400);
      t.view.devicePixelRatio = 2.8125;
      addTearDown(t.view.reset);
      d.downloads.downloads.add(dl('a', 'm4b'));
      await t.runAsync(() => d.downloads.library.add(_book));
      await openLibrary(t, d);
      await t.tap(find.byKey(const Key('search-button')));
      await t.pumpAndSettle();
      await t.enterText(find.byKey(const Key('search-field')), 'zzz');
      await t.pumpAndSettle();
      expect(find.text('No books on this phone match "zzz".'), findsOneWidget);
    });
  });

  group('wording', () {
    test("the computer's share is last known when offline", () {
      const p = ChunkProgress(saved: 10, total: 100, preparing: 23, bytes: 0);
      expect(chunkProgressText(p), contains('your computer is 77% done'));
      expect(
        chunkProgressText(p, lastKnown: true),
        contains('your computer was 77% done'),
      );
    });

    test('a skip past unsaved parts is said', () {
      expect(
        streamStatusMessage(StreamStatus.skippedUnsaved),
        skippedUnsavedMessage,
      );
      expect(skippedUnsavedMessage, contains("isn't on this phone"));
    });
  });

  group('layout', () {
    testWidgets('the bottom bar on every width', (t) async {
      final d = await makeDeps(ConnStatus.searching);
      t.view.devicePixelRatio = 1;
      addTearDown(t.view.reset);
      for (final size in const [
        Size(400, 850),
        Size(850, 400),
        Size(1700, 1380),
      ]) {
        t.view.physicalSize = size;
        await t.pumpWidget(KotobaApp(deps: d));
        await t.pumpAndSettle();
        expect(find.byType(NavigationBar), findsOneWidget);
        expect(find.byType(NavigationRail), findsNothing);
      }
    });

    test('48dp touch areas and standard density on every platform', () {
      for (final b in Brightness.values) {
        final th = kotobaTheme(b);
        expect(th.materialTapTargetSize, MaterialTapTargetSize.padded);
        expect(th.visualDensity, VisualDensity.standard);
      }
    });
  });
}
