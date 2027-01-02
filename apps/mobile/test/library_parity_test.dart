// The Library's book menu, bulk actions and shelves, on par with the
// desktop's library page.
import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:kotoba_companion/app.dart';
import 'package:kotoba_companion/logic/library_view.dart';
import 'package:kotoba_companion/player/book_actions.dart';
import 'package:kotoba_companion/player/player_controller.dart';
import 'package:kotoba_companion/player/player_store.dart';
import 'package:kotoba_companion/protocol/models.dart';
import 'package:kotoba_companion/screens/book_menu.dart';
import 'package:kotoba_companion/screens/downloads_screen.dart';
import 'package:kotoba_companion/state/home_tab.dart'
    show homeTab, kDownloadsTab, kLibraryTab;
import 'package:kotoba_companion/state/app_state.dart';
import 'package:kotoba_companion/storage/download.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'player_test.dart' show FakeBackend;
import 'widget_test.dart' show FakeApi, makeDeps, showComputer;

DocSummary book(
  String id, {
  String? title,
  bool finished = false,
  String status = 'ready',
  String? audioMode,
  String? preparedAt,
}) => DocSummary(
  id: id,
  title: title ?? 'Book $id',
  filename: '$id.epub',
  format: 'epub',
  status: status,
  hasCover: false,
  finished: finished,
  audioMode: audioMode,
  preparedAt: preparedAt,
);

DesktopQueueItem queued(
  String id, {
  String state = 'queued',
  int pos = 1,
  bool waitsForVoice = false,
}) => DesktopQueueItem(
  docId: id,
  title: id,
  position: pos,
  state: state,
  total: 10,
  ready: 4,
  waitsForVoice: waitsForVoice,
);

class _Api extends FakeApi {
  _Api(this.docs, {this.queue = const DesktopQueue()});
  List<DocSummary> docs;
  DesktopQueue queue;
  final calls = <String>[];

  @override
  Future<List<DocSummary>> listDocs() async {
    lists++;
    if (failLists) throw ApiException(500, 'x');
    return docs;
  }

  /// A computer that takes long to answer, or doesn't.
  Completer<void>? answer;
  @override
  Future<List<ExportItem>> listExports(
    String docId, {
    bool partial = false,
  }) async {
    await answer?.future;
    return const [];
  }

  int lists = 0;
  bool failLists = false;

  /// Only an import may ask: the phone has collections of its own.
  List<PhoneCollection>? collections;
  @override
  Future<List<PhoneCollection>> listCollections() async {
    calls.add('read collections');
    return collections ?? (throw ApiException(500, 'x'));
  }

  @override
  Future<DesktopQueue> desktopQueue() async => queue;
  @override
  Future<DocSummary> setFinished(String docId, bool finished) async {
    await answer?.future;
    calls.add('finished $docId $finished');
    docs = [
      for (final d in docs)
        d.id == docId ? book(d.id, title: d.title, finished: finished) : d,
    ];
    return docs.firstWhere((d) => d.id == docId);
  }

  @override
  Future<void> deleteDoc(String docId) async {
    calls.add('delete $docId');
    docs = [
      for (final d in docs)
        if (d.id != docId) d,
    ];
  }

  @override
  Future<DesktopQueue> enqueue(List<String> docIds, {int? position}) async {
    calls.add('enqueue ${docIds.join(',')} @$position');
    return queue;
  }

  @override
  Future<DesktopQueue> dequeue(String docId) async {
    calls.add('dequeue $docId');
    return queue;
  }
}

void main() {
  group('book menu entries', () {
    test('a plain ready book', () {
      expect(bookMenuActions(book('a')), [
        BookMenuAction.finish,
        BookMenuAction.download,
        BookMenuAction.prepare,
        BookMenuAction.learn,
        BookMenuAction.collections,
        BookMenuAction.edit,
        BookMenuAction.reextract,
        BookMenuAction.delete,
      ]);
    });

    test('finished, waiting in the queue, already on the phone', () {
      final a = bookMenuActions(
        book('a', finished: true),
        queued: queued('a'),
        onPhone: true,
      );
      expect(a, contains(BookMenuAction.unfinish));
      expect(a, isNot(contains(BookMenuAction.finish)));
      expect(
        a,
        containsAllInOrder([
          BookMenuAction.prepareNext,
          BookMenuAction.dequeue,
        ]),
      );
      expect(a, isNot(contains(BookMenuAction.prepare)));
      expect(a, isNot(contains(BookMenuAction.download)));
    });

    test('being made: only Remove from queue', () {
      final a = bookMenuActions(
        book('a'),
        queued: queued('a', state: 'generating', pos: 0),
      );
      expect(a, contains(BookMenuAction.dequeue));
      expect(a, isNot(contains(BookMenuAction.prepareNext)));
    });

    test('prepared: Remove from Prepared and Download, no Prepare', () {
      final a = bookMenuActions(book('a'), prepared: true);
      expect(a, contains(BookMenuAction.unprepare));
      expect(a, contains(BookMenuAction.download));
      expect(a, isNot(contains(BookMenuAction.prepare)));
    });

    test('prepared, its text on the phone: Send to phone gets the audio '
        '(#344)', () {
      final a = bookMenuActions(
        book('a'),
        prepared: true,
        onPhone: true,
        audioOnPhone: false,
      );
      expect(a, contains(BookMenuAction.download));
      expect(
        bookMenuState(
          book('a'),
          prepared: true,
          onPhone: true,
          audioOnPhone: false,
        ),
        contains('Its text on this phone'),
      );
      // With its audio here or coming: nothing to send.
      expect(
        bookMenuActions(
          book('a'),
          prepared: true,
          onPhone: true,
          audioOnPhone: true,
        ),
        isNot(contains(BookMenuAction.download)),
      );
    });

    test('a book still being read in: no finish, prepare or re-extract', () {
      final a = bookMenuActions(book('a', status: 'extracting'));
      expect(a, [
        BookMenuAction.collections,
        BookMenuAction.edit,
        BookMenuAction.delete,
      ]);
    });
  });

  group('Prepared shelf and queue status', () {
    final full = book('p', audioMode: 'full', preparedAt: '2026-12-01T10:00');
    test('prepared = asked for, finished, and out of the queue', () {
      expect(isPrepared(full), isTrue);
      expect(isPrepared(full, queued: {'p'}), isFalse);
      expect(isPrepared(book('x', audioMode: 'full')), isFalse);
      expect(isPrepared(book('y', preparedAt: '2026-12-01T10:00')), isFalse);
      expect(filterShelf([full, book('z')], shelfPrepared).map((d) => d.id), [
        'p',
      ]);
    });

    test('card status words', () {
      expect(queueStatus(null), isNull);
      expect(queueStatus(queued('a', pos: 1)), 'Up next · #2');
      expect(
        queueStatus(queued('a', state: 'generating', pos: 0)),
        'Preparing 40%',
      );
      expect(queueStatus(queued('a'), paused: true), 'Paused');
      // Read to a listener on the processor while the queue is held.
      expect(
        queueStatus(queued('a', state: 'generating'), paused: true),
        'Preparing 40%',
      );
      expect(queueStatus(queued('a', state: 'failed')), "Couldn't finish");
      final waits = queued('a', waitsForVoice: true);
      expect(queueStatus(waits), 'Waiting for the voice');
      expect(queueStatus(waits, paused: true), 'Paused');
    });

    test("the Downloads tab says when the computer's voice isn't running", () {
      const says = 'Waiting for the voice to start';
      const on = DesktopQueue();
      final waits = queued('a', waitsForVoice: true);
      expect(queueItemMeta(waits, on), says);
      expect(queueItemMeta(queued('a'), on), '40% prepared');
      expect(queueItemMeta(waits, const DesktopQueue(paused: true)), 'On hold');
      expect(
        queueItemMeta(waits, const DesktopQueue(downloadsPaused: true)),
        'Paused on your computer',
      );
    });

    test('a held queue still shows the book that is listened to', () {
      final read = queued('a', state: 'generating', pos: 0);
      final held = DesktopQueue(items: [read, queued('b')], paused: true);
      expect(held.isGenerating, isTrue);
      expect(queueItemMeta(read, held), 'Preparing');
      expect(queueItemMeta(held.items.last, held), 'On hold');
    });
  });

  group('library screen', () {
    Future<(Deps, _Api)> open(WidgetTester t, _Api api) async {
      t.view.physicalSize = const Size(1080, 2400);
      t.view.devicePixelRatio = 2.8125;
      addTearDown(t.view.reset);
      final d = await makeDeps(ConnStatus.connected);
      d.app.api = api;
      await t.pumpWidget(KotobaApp(deps: d));
      await t.pumpAndSettle();
      await showComputer(t);
      return (d, api);
    }

    testWidgets('Mark as finished from the book menu, with undo', (t) async {
      final (_, api) = await open(t, _Api([book('a', title: 'Credits')]));
      await t.tap(find.byKey(const Key('book-more-a')));
      await t.pumpAndSettle();
      expect(find.byKey(const Key('book-menu')), findsOneWidget);
      await t.tap(find.byKey(const Key('book-menu-finish')));
      await t.pumpAndSettle();
      expect(api.calls, ['finished a true']);
      expect(find.text('Marked as finished'), findsOneWidget);
      // The card reads the change back.
      expect(find.text('Finished'), findsWidgets);
      await t.tap(find.text('Undo'));
      await t.pumpAndSettle();
      expect(api.calls, ['finished a true', 'finished a false']);
    });

    for (final (action, said) in [
      (BookAction.finish, "Couldn't reach your computer"),
      (BookAction.saveMp3, 'Could not start preparing the audiobook'),
    ]) {
      testWidgets('${action.name} that fails after the player was left still '
          'says so', (t) async {
        final (_, api) = await open(t, _Api([book('a')]));
        api.answer = Completer();
        final c = PlayerController(
          download: Download(
            exportId: 'e1',
            docId: 'a',
            docTitle: 'Book a',
            format: 'm4b',
            filename: 'm.m4b',
            path: '/nonexistent/m.m4b',
            sizeBytes: 1,
            downloadedAt: DateTime(2026),
          ),
          backend: FakeBackend(),
          store: PlayerStore(await SharedPreferences.getInstance()),
        );
        addTearDown(c.close);
        // A page with a messenger of its own, as the player has.
        final nav = t.state<NavigatorState>(find.byType(Navigator).first);
        late BuildContext page;
        unawaited(
          nav.push(
            MaterialPageRoute<void>(
              builder: (_) => ScaffoldMessenger(
                child: Scaffold(
                  body: Builder(
                    builder: (context) {
                      page = context;
                      return const Text('The player');
                    },
                  ),
                ),
              ),
            ),
          ),
        );
        await t.pumpAndSettle();
        unawaited(runBookAction(page, c, action, show: (_, _) async {}));
        nav.pop();
        await t.pumpAndSettle();
        expect(find.text('The player'), findsNothing);
        api.answer!.completeError(ApiException(502, 'gone'));
        await t.pumpAndSettle();
        expect(find.text(said), findsOneWidget);
        await t.pumpAndSettle(const Duration(seconds: 5));
      });
    }

    testWidgets('what is deleted on the computer goes from its open page', (
      t,
    ) async {
      DocSummary prepared(String id) =>
          book(id, audioMode: 'full', preparedAt: '2026-12-01T10:00');
      final (_, api) = await open(
        t,
        _Api([prepared('a'), prepared('b'), prepared('c')]),
      );
      await t.drag(find.byKey(const Key('shelf-chips')), const Offset(-300, 0));
      await t.pumpAndSettle();
      expect(find.text('Prepared  3'), findsOneWidget);
      await t.longPress(find.text('Book b'));
      await t.pumpAndSettle();
      expect(find.text('1 selected'), findsOneWidget);
      // On the computer: a's audio deleted, b moved to the Trash.
      api.docs = [book('a'), prepared('c')];
      await t.pump(const Duration(seconds: 10));
      await t.pumpAndSettle();
      expect(find.text('Prepared  1'), findsOneWidget);
      expect(find.text('Book a'), findsOneWidget);
      expect(find.text('Book b'), findsNothing);
      expect(find.text('Select books'), findsOneWidget);
    });

    testWidgets('opening the page lists the computer\'s books again', (
      t,
    ) async {
      final (_, api) = await open(t, _Api([book('a'), book('b')]));
      await t.tap(find.byKey(const Key('computer-close')));
      await t.pumpAndSettle();
      api.docs = [book('a')];
      // Closed, it isn't followed.
      final lists = api.lists;
      await t.pump(const Duration(seconds: 30));
      expect(api.lists, lists);
      await showComputer(t);
      expect(find.text('Book a'), findsOneWidget);
      expect(find.text('Book b'), findsNothing);
    });

    testWidgets('looking again that fails says nothing and keeps the books', (
      t,
    ) async {
      final (_, api) = await open(t, _Api([book('a')]));
      api.failLists = true;
      await t.pump(const Duration(seconds: 10));
      await t.pumpAndSettle();
      expect(find.text('Book a'), findsOneWidget);
      expect(find.text('Try again'), findsNothing);
      api
        ..failLists = false
        ..docs = [book('c')];
      await t.pump(const Duration(seconds: 10));
      await t.pumpAndSettle();
      expect(find.text('Book c'), findsOneWidget);
    });

    testWidgets('a queued book says so and can go first', (t) async {
      final (_, api) = await open(
        t,
        _Api([
          book('a'),
          book('b'),
        ], queue: DesktopQueue(items: [queued('a', pos: 2)])),
      );
      expect(find.text('Up next · #3'), findsOneWidget);
      await t.tap(find.byKey(const Key('book-more-a')));
      await t.pumpAndSettle();
      expect(find.byKey(const Key('book-menu-prepare')), findsNothing);
      await t.tap(find.byKey(const Key('book-menu-prepareNext')));
      await t.pumpAndSettle();
      expect(api.calls, ['enqueue a @0']);
    });

    testWidgets('Delete asks first, then the book leaves the grid', (t) async {
      final (_, api) = await open(t, _Api([book('a', title: 'Gone')]));
      await t.tap(find.byKey(const Key('book-more-a')));
      await t.pumpAndSettle();
      await t.tap(find.byKey(const Key('book-menu-delete')));
      await t.pumpAndSettle();
      expect(find.byKey(const Key('confirm-delete-book')), findsOneWidget);
      await t.tap(find.byKey(const Key('confirm-delete')));
      await t.pumpAndSettle();
      expect(api.calls, ['delete a']);
      expect(find.text('Gone'), findsNothing);
    });

    testWidgets('Add to collection toggles the book on a shelf', (t) async {
      final (d, api) = await open(t, _Api([book('a')]));
      final own = d.downloads.collections..create('Holiday');
      await t.pumpAndSettle();
      final lists = api.lists;
      await t.tap(find.byKey(const Key('book-more-a')));
      await t.pumpAndSettle();
      await t.tap(find.byKey(const Key('book-menu-collections')));
      await t.pumpAndSettle();
      final holiday = find.byKey(Key('collection-${own.all.single.id}'));
      await t.tap(holiday);
      await t.pumpAndSettle();
      expect(own.all.single.bookIds, {'a'});
      await t.tap(holiday);
      await t.pumpAndSettle();
      expect(own.all.single.bookIds, isEmpty);
      // The phone's own: the computer hears nothing of it.
      expect(api.calls, isEmpty);
      expect(api.lists, lists);
    });

    testWidgets('selection: Mark as finished for every selected book', (
      t,
    ) async {
      final (_, api) = await open(
        t,
        _Api([book('a', title: 'One'), book('b', title: 'Two')]),
      );
      await t.longPress(find.text('One').last);
      await t.pumpAndSettle();
      await t.tap(find.text('Two').last);
      await t.pumpAndSettle();
      // The action bar takes the bottom of the page while selecting.
      expect(find.byKey(const Key('selection-actions')), findsOneWidget);
      await t.tap(find.byKey(const Key('selection-more')));
      await t.pumpAndSettle();
      await t.tap(find.byKey(const Key('selection-more-finish')));
      await t.pumpAndSettle();
      expect(api.calls, containsAll(['finished a true', 'finished b true']));
      expect(find.text('2 books marked as finished'), findsOneWidget);
      expect(find.byKey(const Key('selection-bar')), findsNothing);
      expect(find.byKey(const Key('selection-actions')), findsNothing);
    });

    testWidgets('selection: Send puts every book in the Library (#344)', (
      t,
    ) async {
      final (d, _) = await open(
        t,
        _Api([book('a', title: 'One'), book('b', title: 'Two')]),
      );
      await t.longPress(find.text('One').last);
      await t.pumpAndSettle();
      await t.tap(find.text('Two').last);
      await t.pumpAndSettle();
      await t.tap(find.byKey(const Key('send-selected')));
      await t.pumpAndSettle();
      expect(d.downloads.library.ids, {'a', 'b'});
      expect(find.text('2 books sent to this phone'), findsOneWidget);
      // Marked as on the phone, and on its shelf.
      expect(find.byKey(const Key('shelf-on-phone')), findsOneWidget);
      // The Library has them now.
      await t.tap(find.byKey(const Key('computer-close')));
      await t.pumpAndSettle();
      expect(find.text('One'), findsOneWidget);
      expect(find.text('Two'), findsOneWidget);
    });

    testWidgets('sending every book offers the computer\'s collections', (
      t,
    ) async {
      final (d, _) = await open(
        t,
        _Api([book('a', title: 'One'), book('b', title: 'Two')])
          ..collections = const [
            PhoneCollection(id: 'k1', name: 'Holiday', bookIds: {'b'}),
          ],
      );
      Future<void> sendAll() async {
        await t.tap(find.byKey(const Key('select-button')));
        await t.pumpAndSettle();
        await t.tap(find.byKey(const Key('select-all')));
        await t.pumpAndSettle();
        await t.tap(find.byKey(const Key('send-selected')));
        await t.pumpAndSettle();
      }

      final own = d.downloads.collections;
      final offer = find.byKey(const Key('offer-collections'));
      await sendAll();
      expect(offer, findsOneWidget);
      await t.tap(find.text('No'));
      await t.pumpAndSettle();
      expect(own.all, isEmpty);
      await sendAll();
      await t.tap(find.byKey(const Key('offer-collections-go')));
      await t.pumpAndSettle();
      expect(own.all.single.name, 'Holiday');
      expect(own.all.single.bookIds, {'b'});
      expect(find.text('Imported 1 collection'), findsOneWidget);
      // Nothing new to import: not asked again.
      await sendAll();
      expect(offer, findsNothing);
    });

    testWidgets('after sending, the message leads to Downloads (#344)', (
      t,
    ) async {
      await open(t, _Api([book('a', title: 'One')]));
      await t.longPress(find.text('One').last);
      await t.pumpAndSettle();
      await t.tap(find.byKey(const Key('send-selected')));
      await t.pumpAndSettle();
      await t.tap(find.text('Downloads').last);
      await t.pumpAndSettle();
      // The computer's page went back up; the shell shows Downloads.
      expect(find.byKey(const Key('computer-close')), findsNothing);
      expect(homeTab.value, kDownloadsTab);
      homeTab.value = kLibraryTab;
    });

    testWidgets('selection More: Delete asks, then every book leaves', (
      t,
    ) async {
      final (_, api) = await open(
        t,
        _Api([
          book('a', title: 'One'),
          book('b', title: 'Two'),
          book('c', title: 'Three'),
        ]),
      );
      await t.longPress(find.text('One').last);
      await t.pumpAndSettle();
      await t.tap(find.text('Two').last);
      await t.pumpAndSettle();
      await t.tap(find.byKey(const Key('selection-more')));
      await t.pumpAndSettle();
      expect(find.text('2 books selected'), findsOneWidget);
      // Nothing selected is queued, so no Remove from queue.
      expect(find.byKey(const Key('selection-more-dequeue')), findsNothing);
      await t.tap(find.byKey(const Key('selection-more-delete')));
      await t.pumpAndSettle();
      expect(find.text('Delete 2 books?'), findsOneWidget);
      await t.tap(find.byKey(const Key('confirm-delete')));
      await t.pumpAndSettle();
      expect(api.calls, ['delete a', 'delete b']);
      expect(
        find.text('2 books moved to the Trash on your computer'),
        findsOneWidget,
      );
      expect(find.text('One'), findsNothing);
      expect(find.text('Three'), findsWidgets);
      expect(find.byKey(const Key('selection-actions')), findsNothing);
    });

    testWidgets(
      'selection More: Mark as unfinished, and cancel deletes nothing',
      (t) async {
        final (_, api) = await open(
          t,
          _Api([book('a', title: 'One', finished: true)]),
        );
        await t.longPress(find.text('One').last);
        await t.pumpAndSettle();
        await t.tap(find.byKey(const Key('selection-more')));
        await t.pumpAndSettle();
        await t.tap(find.byKey(const Key('selection-more-delete')));
        await t.pumpAndSettle();
        await t.tap(find.text('Cancel'));
        await t.pumpAndSettle();
        expect(api.calls, isEmpty);
        await t.tap(find.byKey(const Key('selection-more')));
        await t.pumpAndSettle();
        await t.tap(find.byKey(const Key('selection-more-unfinish')));
        await t.pumpAndSettle();
        expect(api.calls, ['finished a false']);
        expect(find.text('1 book marked as unfinished'), findsOneWidget);
      },
    );

    testWidgets('an empty smart shelf is not shown (#294)', (t) async {
      await open(t, _Api([book('a'), book('b')]));
      expect(find.byKey(const Key('shelf-prepared')), findsNothing);
      expect(find.byKey(const Key('shelf-all')), findsOneWidget);
    });

    testWidgets('the shelves include Prepared and a Manage chip', (t) async {
      final (d, api) = await open(
        t,
        _Api([
          book('a', audioMode: 'full', preparedAt: '2026-12-01T10:00'),
          book('b'),
        ]),
      );
      d.downloads.collections.create('Holiday');
      await t.pumpAndSettle();
      // The chip row is a horizontal list: chips past the edge aren't built.
      final chips = find
          .descendant(
            of: find.byKey(const Key('shelf-chips')),
            matching: find.byType(Scrollable),
          )
          .first;
      await t.scrollUntilVisible(
        find.byKey(const Key('shelf-prepared')),
        100,
        scrollable: chips,
      );
      expect(find.text('Prepared  1'), findsOneWidget);
      await t.scrollUntilVisible(
        find.byKey(const Key('manage-collections-chip')),
        100,
        scrollable: chips,
      );
      await t.tap(find.byKey(const Key('manage-collections-chip')));
      await t.pumpAndSettle();
      expect(find.byKey(const Key('manage-collections')), findsOneWidget);
      expect(find.text('Holiday'), findsWidgets);

      await t.enterText(
        find.byKey(const Key('new-collection-name')),
        'holiday',
      );
      await t.pump();
      await t.tap(find.byKey(const Key('create-collection')));
      await t.pumpAndSettle();
      expect(
        find.text('You already have a collection called “holiday”.'),
        findsOneWidget,
      );
      expect(api.calls, isEmpty);
    });

    testWidgets("the computer's books: search, a shelf, and Back", (t) async {
      final (d, _) = await open(
        t,
        _Api([
          book('a', title: 'Alpha'),
          book('b', title: 'Beta', finished: true),
        ]),
      );
      final own = d.downloads.collections..create('Holiday', books: ['a']);
      await t.pumpAndSettle();
      Finder field() => find.byKey(const Key('search-field'));

      await t.tap(find.byKey(const Key('search-button')).last);
      await t.pumpAndSettle();
      expect(find.text("Search your computer's books"), findsOneWidget);
      await t.enterText(field(), 'bet');
      await t.pumpAndSettle();
      expect(find.text('Beta'), findsWidgets);
      expect(find.text('Alpha'), findsNothing);
      await t.enterText(field(), 'zzz');
      await t.pumpAndSettle();
      expect(find.text('No books match "zzz".'), findsOneWidget);

      // Back closes the search, not the page.
      await t.binding.handlePopRoute();
      await t.pumpAndSettle();
      expect(field(), findsNothing);
      expect(find.byKey(const Key('computer-close')), findsOneWidget);
      expect(find.text('Alpha'), findsWidgets);

      // A collection's shelf; the same chip again shows all books.
      final shelf = find.byKey(
        Key('shelf-${collectionShelf(own.all.single.id)}'),
      );
      await t.drag(find.byKey(const Key('shelf-chips')), const Offset(-600, 0));
      await t.pumpAndSettle();
      await t.tap(shelf);
      await t.pumpAndSettle();
      expect(find.text('Alpha'), findsWidgets);
      expect(find.text('Beta'), findsNothing);
      await t.tap(shelf);
      await t.pumpAndSettle();
      expect(find.text('Beta'), findsWidgets);

      await t.binding.handlePopRoute();
      await t.pumpAndSettle();
      expect(find.byKey(const Key('computer-close')), findsNothing);
    });
  });
}
