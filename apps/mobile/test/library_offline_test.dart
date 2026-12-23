// The Library is the books on this phone, with or without the computer; the
// Computer tab lists the computer's (#344).
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:kotoba_companion/logic/library_view.dart';
import 'package:kotoba_companion/app.dart';
import 'package:kotoba_companion/logic/library_cache.dart';
import 'package:kotoba_companion/player/player_screen.dart';
import 'package:kotoba_companion/protocol/models.dart';
import 'package:kotoba_companion/state/app_state.dart';
import 'package:kotoba_companion/widgets/doc_card.dart';

import 'ui_overhaul_test.dart' show dl;
import 'widget_test.dart' show FakeApi, makeDeps, showComputer;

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

Future<void> openLibrary(
  WidgetTester t,
  Deps d, {
  String tab = 'Library',
}) async {
  t.view.physicalSize = const Size(1080, 2400);
  t.view.devicePixelRatio = 2.8125;
  addTearDown(t.view.reset);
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

  testWidgets('the Library is the books on this phone, the same offline as '
      'online (#344)', (t) async {
    final d = await makeDeps(ConnStatus.searching);
    await d.app.desktopStore.saveCachedLibrary(
      encodeLibraryCache([_alpha, _beta], const []),
    );
    await d.downloads.library.add(_alpha);
    await openLibrary(t, d);
    expect(find.byKey(const Key('library-unreachable')), findsNothing);
    expect(find.text('Alpha'), findsWidgets);
    expect(find.text('Beta'), findsNothing);
    // No book has all its audio here: it opens on All books.
    expect(find.text('All books  1'), findsOneWidget);
    // Every book here is on the phone: no shelf of its own for that.
    expect(find.byKey(const Key('shelf-on-phone')), findsNothing);
    await t.scrollUntilVisible(
      find.byKey(const Key('shelf-in-progress')),
      100,
      scrollable: find.descendant(
        of: find.byKey(const Key('shelf-chips')),
        matching: find.byType(Scrollable),
      ),
    );
    await t.tap(find.byKey(const Key('shelf-in-progress')));
    await t.pumpAndSettle();
    expect(find.text('Alpha'), findsWidgets);
    // Back in reach: still the same books.
    d.app.status = ConnStatus.connected;
    d.app.api = FakeApi();
    d.app.notifyListeners();
    await t.pumpAndSettle();
    expect(find.text('Beta'), findsNothing);
    expect(find.text('In progress  1'), findsOneWidget);
  });

  testWidgets('the Library opens on the books with all their audio; the '
      'rest are a tap away (#344)', (t) async {
    final d = await makeDeps(ConnStatus.searching);
    await d.downloads.library.addAll([_alpha, _beta]);
    d.downloads.downloads.add(dl('a', 'm4b')); // Alpha's whole file
    await openLibrary(t, d);
    // Wide enough for every chip.
    t.view.physicalSize = const Size(1600, 2400);
    t.view.devicePixelRatio = 1;
    await t.pumpAndSettle();
    expect(find.text('Full audio  1'), findsOneWidget);
    expect(find.text('Alpha'), findsWidgets);
    expect(find.text('Beta'), findsNothing);
    // The drop-down: every book on the phone.
    Future<void> pick(AudioFilter f) async {
      await t.tap(find.byKey(const Key('audio-filter')));
      await t.pumpAndSettle();
      await t.tap(find.byKey(Key('dropdown-chip-$f')));
      await t.pumpAndSettle();
    }

    await pick(AudioFilter.all);
    expect(find.text('Beta'), findsWidgets);
    expect(find.text('All books  2'), findsOneWidget);
    // Only those the phone voice reads (in part).
    await pick(AudioFilter.partial);
    expect(find.text('Partial audio  1'), findsOneWidget);
    expect(find.text('Beta'), findsWidgets);
    expect(find.text('Alpha'), findsNothing);
    // The shelves filter within it.
    expect(find.text('Not started  1'), findsOneWidget);
    // A search looks through every book, whatever the audio.
    await pick(AudioFilter.full);
    await t.tap(find.byKey(const Key('search-button')));
    await t.pumpAndSettle();
    await t.enterText(find.byKey(const Key('search-field')), 'Beta');
    await t.pumpAndSettle();
    expect(find.text('Beta'), findsWidgets);
  });

  testWidgets('with no book in full audio the Library opens on All books, '
      'and on Full audio once one is (#344)', (t) async {
    final d = await makeDeps(ConnStatus.searching);
    await d.downloads.library.addAll([_alpha, _beta]);
    await openLibrary(t, d);
    expect(find.text('All books  2'), findsOneWidget);
    // Alpha's audiobook arrives.
    d.downloads.downloads.add(dl('a', 'm4b'));
    d.downloads.notifyListeners();
    await t.pumpAndSettle();
    expect(find.text('Full audio  1'), findsOneWidget);
    expect(find.text('Beta'), findsNothing);
  });

  testWidgets('an empty audio filter says why (#344)', (t) async {
    final d = await makeDeps(ConnStatus.searching);
    await d.downloads.library.add(_alpha);
    d.downloads.downloads.add(dl('a', 'm4b'));
    await openLibrary(t, d);
    await t.tap(find.byKey(const Key('audio-filter')));
    await t.pumpAndSettle();
    await t.tap(find.byKey(Key('dropdown-chip-${AudioFilter.partial}')));
    await t.pumpAndSettle();
    expect(
      find.text('Every book on this phone has all its audio.'),
      findsOneWidget,
    );
  });

  testWidgets('offline, holding a book shows its menu and opens nothing '
      '(#334)', (t) async {
    final d = await makeDeps(ConnStatus.searching);
    await d.downloads.library.add(_alpha);
    d.downloads.downloads.add(dl('a', 'm4b'));
    await openLibrary(t, d);
    // On its cover: its title is under the navigation bar.
    final card = find.ancestor(
      of: find.text('Alpha').last,
      matching: find.byType(DocCard),
    );
    await t.longPressAt(t.getTopLeft(card) + const Offset(40, 40));
    await t.pumpAndSettle();
    expect(find.byKey(const Key('phone-book-menu')), findsOneWidget);
    // Offline: nothing that needs the computer.
    expect(find.byKey(const Key('phone-book-finish')), findsNothing);
    expect(find.byKey(const Key('phone-book-remove')), findsOneWidget);
    expect(find.byKey(const Key('selection-bar')), findsNothing);
    expect(find.byType(PlayerScreen), findsNothing);
  });

  testWidgets('with nothing on the phone it says how to get books', (t) async {
    final d = await makeDeps(ConnStatus.searching);
    await d.app.desktopStore.saveCachedLibrary(
      encodeLibraryCache([_alpha, _beta], const []),
    );
    await openLibrary(t, d);
    expect(find.byKey(const Key('library-empty')), findsOneWidget);
    expect(find.byKey(const Key('library-unreachable')), findsNothing);
  });

  testWidgets('the Computer tab lists every book, with an "On this phone" '
      'shelf', (t) async {
    final d = await makeDeps(ConnStatus.connected);
    await d.downloads.library.add(
      const DocSummary(
        id: 'd1',
        title: 'A',
        filename: 'a.pdf',
        format: 'pdf',
        status: 'ready',
        hasCover: false,
      ),
    );
    await openLibrary(t, d, tab: 'Computer');
    expect(find.byKey(const Key('shelf-all')), findsOneWidget);
    expect(find.byKey(const Key('shelf-on-phone')), findsOneWidget);
  });

  testWidgets("offline the computer's name stays; its page says it is out "
      'of reach (#344)', (t) async {
    final d = await makeDeps(ConnStatus.searching);
    await d.app.desktopStore.saveCachedLibrary(
      encodeLibraryCache([_alpha, _beta], const []),
    );
    await openLibrary(t, d);
    expect(find.bySemanticsLabel(RegExp('^Not connected to ')), findsOneWidget);
    await showComputer(t);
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
