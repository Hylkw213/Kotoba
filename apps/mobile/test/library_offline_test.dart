// The Library without the computer: the copy saved last time it loaded, or
// (with none) the books on this phone, instead of "Can't reach Kotoba".
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:kotoba_companion/app.dart';
import 'package:kotoba_companion/logic/library_cache.dart';
import 'package:kotoba_companion/player/player_screen.dart';
import 'package:kotoba_companion/protocol/models.dart';
import 'package:kotoba_companion/state/app_state.dart';
import 'package:kotoba_companion/widgets/doc_card.dart';

import 'ui_overhaul_test.dart' show dl;
import 'widget_test.dart' show makeDeps;

const _alpha = DocSummary(
  id: 'a',
  title: 'Alpha',
  filename: 'alpha.epub',
  format: 'epub',
  status: 'ready',
  hasCover: true,
  author: 'Ann Author',
  readingProgress: .4,
  positionSentenceId: 'b3:s1',
  positionOffsetS: 1.5,
  collectionIds: ['c1'],
);
const _beta = DocSummary(
  id: 'b',
  title: 'Beta',
  filename: 'beta.pdf',
  format: 'pdf',
  status: 'ready',
  hasCover: false,
);

Future<void> openLibrary(WidgetTester t, Deps d) async {
  t.view.physicalSize = const Size(1080, 2400);
  t.view.devicePixelRatio = 2.8125;
  addTearDown(t.view.reset);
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

void main() {
  group('library cache', () {
    test('round trip keeps what the Library shows', () {
      final c = decodeLibraryCache(
        encodeLibraryCache(
          [_alpha, _beta],
          [const PhoneCollection(id: 'c1', name: 'Shelf')],
        ),
      )!;
      final a = c.docs.first;
      expect(c.docs.map((d) => d.id), ['a', 'b']);
      expect(
        (a.title, a.author, a.readingProgress, a.positionSentenceId),
        ('Alpha', 'Ann Author', .4, 'b3:s1'),
      );
      expect(a.positionOffsetS, 1.5);
      expect(a.collectionIds, ['c1']);
      expect(c.collections.single.name, 'Shelf');
    });

    test('nothing stored or unreadable: null', () {
      expect(decodeLibraryCache(null), isNull);
      expect(decodeLibraryCache('{not json'), isNull);
    });
  });

  testWidgets('offline with a saved copy: only the books on this phone', (
    t,
  ) async {
    final d = await makeDeps(ConnStatus.searching);
    await d.app.desktopStore.saveCachedLibrary(
      encodeLibraryCache([_alpha, _beta], const []),
    );
    d.downloads.downloads.add(dl('a', 'm4b'));
    await openLibrary(t, d);
    expect(find.byKey(const Key('library-unreachable')), findsNothing);
    expect(find.byKey(const Key('offline-strip')), findsOneWidget);
    expect(find.text('Alpha'), findsWidgets);
    expect(find.text('Beta'), findsNothing);
    // "All" is the books on the phone; no separate "On this phone" chip.
    expect(find.text('All  1'), findsOneWidget);
    expect(find.byKey(const Key('shelf-on-phone')), findsNothing);
    // Shelves and search only look at those too.
    await t.tap(find.byKey(const Key('shelf-in-progress')));
    await t.pumpAndSettle();
    expect(find.text('Alpha'), findsWidgets);
    expect(find.text('Beta'), findsNothing);
  });

  testWidgets('offline, press and hold says selecting needs the computer, '
      'and opens nothing (#334)', (t) async {
    final d = await makeDeps(ConnStatus.searching);
    await d.app.desktopStore.saveCachedLibrary(
      encodeLibraryCache([_alpha, _beta], const []),
    );
    d.downloads.downloads.add(dl('a', 'm4b'));
    await openLibrary(t, d);
    // On its cover: its title is under the navigation bar.
    final card = find.ancestor(
      of: find.text('Alpha').last,
      matching: find.byType(DocCard),
    );
    await t.longPressAt(t.getTopLeft(card) + const Offset(40, 40));
    await t.pumpAndSettle();
    expect(
      find.text('Selecting books needs your computer. Connect to it first.'),
      findsOneWidget,
    );
    expect(find.byKey(const Key('selection-bar')), findsNothing);
    expect(find.byType(PlayerScreen), findsNothing);
  });

  testWidgets('offline with a saved copy but nothing downloaded: why', (
    t,
  ) async {
    final d = await makeDeps(ConnStatus.searching);
    await d.app.desktopStore.saveCachedLibrary(
      encodeLibraryCache([_alpha, _beta], const []),
    );
    await openLibrary(t, d);
    expect(find.byKey(const Key('library-unreachable')), findsOneWidget);
  });

  testWidgets('online: every book, and the "On this phone" shelf', (t) async {
    final d = await makeDeps(ConnStatus.connected);
    d.downloads.downloads.add(dl('d1', 'm4b'));
    await openLibrary(t, d);
    expect(find.byKey(const Key('offline-strip')), findsNothing);
    expect(find.byKey(const Key('shelf-all')), findsOneWidget);
    expect(find.byKey(const Key('shelf-on-phone')), findsOneWidget);
  });

  testWidgets('offline with no saved copy: the books on this phone', (t) async {
    final d = await makeDeps(ConnStatus.searching);
    d.downloads.downloads.add(dl('a', 'm4b'));
    await openLibrary(t, d);
    expect(find.byKey(const Key('library-unreachable')), findsNothing);
    expect(find.text('Title a'), findsWidgets);
  });

  testWidgets('offline with nothing at all: still says it cannot reach', (
    t,
  ) async {
    final d = await makeDeps(ConnStatus.searching);
    await openLibrary(t, d);
    expect(find.byKey(const Key('library-unreachable')), findsOneWidget);
  });

  testWidgets('loading the library while connected saves a copy', (t) async {
    final d = await makeDeps(ConnStatus.connected);
    await openLibrary(t, d);
    final c = decodeLibraryCache(d.app.desktopStore.cachedLibrary);
    expect(c, isNotNull);
    expect(c!.docs, isNotEmpty);
  });
}
