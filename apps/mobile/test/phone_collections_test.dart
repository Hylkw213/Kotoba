// The phone's own collections (ADR 62): kept on the phone, never sent to the
// computer, and only added to by an import the user asks for.
import 'dart:convert';
import 'dart:io';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:kotoba_companion/app.dart';
import 'package:kotoba_companion/logic/collection_name.dart';
import 'package:kotoba_companion/logic/library_cache.dart';
import 'package:kotoba_companion/protocol/models.dart';
import 'package:kotoba_companion/screens/book_menu.dart' show importedText;
import 'package:kotoba_companion/state/app_state.dart';
import 'package:kotoba_companion/state/computer_library.dart';
import 'package:kotoba_companion/state/download_manager.dart';
import 'package:kotoba_companion/state/phone_collections.dart';
import 'package:kotoba_companion/storage/stores.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'widget_test.dart' show FakeApi, makeDeps;

const _doc = DocSummary(
  id: 'doc-a',
  title: 'Alpha',
  filename: 'alpha.epub',
  format: 'epub',
  status: 'ready',
  hasCover: false,
);

PhoneCollection theirs(String name, [Set<String> books = const {}]) =>
    PhoneCollection(id: 'pc-$name', name: name, bookIds: books);

/// What version 1.1 kept of the computer's library.
String oldCache() => jsonEncode({
  'docs': [
    {
      ..._doc.toJson(),
      'collection_ids': ['k2', 'k1'],
    },
    {..._doc.toJson(), 'id': 'doc-b', 'collection_ids': <String>[]},
  ],
  'collections': [
    {'id': 'k2', 'name': 'Sci-fi'},
    {'id': 'k1', 'name': 'Holiday'},
    {'id': 'k3', 'name': 'Empty'},
  ],
});

class _Api extends FakeApi {
  List<PhoneCollection>? collections;
  int asked = 0;
  @override
  Future<List<PhoneCollection>> listCollections() async {
    asked++;
    return collections ?? (throw const SocketException('gone'));
  }
}

void main() {
  late Directory dir;
  late File file;
  setUp(() {
    dir = Directory.systemTemp.createTempSync('kotoba-collections');
    file = File('${dir.path}/phone_collections.json');
  });
  tearDown(() => dir.deleteSync(recursive: true));

  PhoneCollections start([List<PhoneCollection> Function()? takeOver]) =>
      PhoneCollections(file: file, takeOver: takeOver);
  Map<String, List<String>> shown(PhoneCollections c) => {
    for (final x in c.all) x.name: [...x.bookIds],
  };

  group('names', () {
    String key(String s) => collectionNameKey(s);
    test('the case and how a letter is stored do not matter', () {
      expect(key('HOLIDAY'), key('holiday'));
      expect(key('Cafe\u0301'), key('CAFÉ'));
      expect(key('ガ'), key('カ\u3099'));
      expect(key('한'), key('\u1112\u1161\u11ab'));
      expect(key('Straße'), key('STRASSE'));
      expect(key('ΟΔΟΣ'), key('οδος'));
    });
    test('another letter is another name', () {
      expect(key('Café'), isNot(key('Cafe')));
      expect(key('ı'), isNot(key('i')));
      expect(key('İ'), isNot(key('i')));
    });
    test('kept with single spaces, at most 100 characters', () {
      expect(cleanCollectionName('  Sci \n fi '), 'Sci fi');
      expect(cleanCollectionName('😀' * 101), '😀' * 100);
    });
  });

  group('on the phone', () {
    test('changes survive a restart', () {
      start()
        ..create('Holiday', books: ['doc-a'])
        ..create('Work');
      var c = start();
      expect(shown(c), {
        'Holiday': ['doc-a'],
        'Work': <String>[],
      });
      final [holiday, work] = [for (final x in c.all) x.id];
      c
        ..setBooks(work, ['doc-b', 'doc-c'], true)
        ..setBooks(work, ['doc-b'], false)
        ..rename(holiday, ' Summer  trip ');
      c = start();
      expect(shown(c), {
        'Summer trip': ['doc-a'],
        'Work': ['doc-c'],
      });
      c.delete(holiday);
      expect(shown(start()), {
        'Work': ['doc-c'],
      });
    });

    test('a name is used once', () {
      final c = start()
        ..create('Holiday')
        ..create('Work');
      final taken = throwsA(isA<CollectionNameTaken>());
      expect(() => c.create('HOLIDAY'), taken);
      expect(() => c.rename(c.all.last.id, 'holiday '), taken);
      // Its own name in another case is free.
      c.rename(c.all.first.id, 'HOLIDAY');
      expect(shown(c).keys, ['HOLIDAY', 'Work']);
    });

    test('a book that is gone for good leaves every collection', () {
      final c = start()
        ..create('A', books: ['phone-1', 'doc-a'])
        ..create('B', books: ['phone-1'])
        ..forgetBook('phone-1');
      expect(shown(c), {
        'A': ['doc-a'],
        'B': <String>[],
      });
    });

    test('a change that cannot be saved is none', () {
      final c = start()..create('Holiday');
      // A folder in the way of the file it writes.
      Directory('${file.path}.tmp').createSync();
      expect(() => c.create('Work'), throwsA(isA<FileSystemException>()));
      expect(shown(c).keys, ['Holiday']);
    });

    test('an unreadable file is kept aside, and nothing is taken over', () {
      file.writeAsStringSync('[{"id": 1');
      var asked = 0;
      List<PhoneCollection> takeOver() {
        asked++;
        return [theirs('Holiday')];
      }

      expect(start(takeOver).all, isEmpty);
      expect(File('${file.path}.bad').readAsStringSync(), '[{"id": 1');
      expect(start(takeOver).all, isEmpty);
      expect(asked, 0);
    });
  });

  group('import', () {
    test('adds what is missing, in the computer\'s order, and removes '
        'nothing', () {
      final c = start()
        ..create('Mine', books: ['doc-m'])
        ..create('Cafe\u0301', books: ['phone-1', 'doc-a']);
      final computer = [
        theirs('Zoo', {'doc-z'}),
        theirs('CAFÉ', {'doc-a', 'doc-b', 'doc-c'}),
        theirs('Empty'),
      ];
      final plan = c.preview(computer);
      expect(shown(c).length, 2, reason: 'a preview changes nothing');
      final r = c.import(computer);
      expect(r, plan);
      expect(r, (created: 2, extended: 1, books: 2));
      final want = {
        'Mine': ['doc-m'],
        'Cafe\u0301': ['phone-1', 'doc-a', 'doc-b', 'doc-c'],
        'Zoo': ['doc-z'],
        'Empty': <String>[],
      };
      expect(shown(c), want);
      expect(shown(start()), want);
    });

    test('a second time changes nothing', () {
      final computer = [
        theirs('Zoo', {'doc-z'}),
        // Made before the computer refused a name twice.
        theirs('zoo', {'doc-y'}),
      ];
      final c = start();
      expect(c.import(computer), (created: 1, extended: 0, books: 0));
      expect(shown(c), {
        'Zoo': ['doc-z', 'doc-y'],
      });
      final before = c.all;
      var told = 0;
      c.addListener(() => told++);
      expect(c.import(computer), (created: 0, extended: 0, books: 0));
      expect(identical(c.all, before), isTrue);
      expect(told, 0);
    });

    test('in words', () {
      expect(
        importedText((created: 2, extended: 1, books: 3)),
        'Imported 2 collections and added 3 books to 1 collection you had',
      );
      expect(
        importedText((created: 0, extended: 2, books: 1)),
        'Added 1 book to 2 collections you had',
      );
      expect(
        importedText((created: 0, extended: 0, books: 0)),
        startsWith('Nothing new'),
      );
    });
  });

  group('the first start after the update', () {
    test('reads what older versions kept; anything else is nothing', () {
      final library = jsonEncode([
        // Known better in the computer's listing.
        {
          'doc': {
            'id': 'doc-b',
            'collection_ids': ['k1'],
          },
        },
        // No longer listed there, still on the phone.
        {
          'doc': {
            'id': 'doc-c',
            'collection_ids': ['k1', 'other-computer'],
          },
        },
      ]);
      expect(
        [
          for (final c in collectionsInCache(oldCache(), library))
            '${c.name}: ${c.bookIds.join(',')}',
        ],
        ['Sci-fi: doc-a', 'Holiday: doc-a,doc-c', 'Empty: '],
      );
      for (final bad in [null, '', '{no', '[]', '{"docs":1}']) {
        expect(collectionsInCache(bad, bad), isEmpty);
      }
      expect(collectionsInCache(encodeLibraryCache([_doc]), null), isEmpty);
    });

    Future<(DownloadManager, SharedPreferences)> app(
      Map<String, Object> stored,
    ) async {
      SharedPreferences.setMockInitialValues(stored);
      final prefs = await SharedPreferences.getInstance();
      final state = AppState(
        desktopStore: DesktopStore(prefs),
        credentialStore: MemoryCredentialStore(),
      );
      addTearDown(state.dispose);
      return (DownloadManager(prefs: prefs, baseDir: dir, app: state), prefs);
    }

    test('takes over the computer\'s collections, once', () async {
      final stored = {'library_cache.v1': oldCache()};
      var (dm, _) = await app(stored);
      expect(shown(dm.collections), {
        'Sci-fi': ['doc-a'],
        'Holiday': ['doc-a'],
        'Empty': <String>[],
      });
      for (final c in dm.collections.all) {
        dm.collections.delete(c.id);
      }
      // The old listing is still there: it isn't looked at again.
      (dm, _) = await app(stored);
      expect(dm.collections.all, isEmpty);
    });

    test('a phone that is full then: the source stays until they are '
        'saved', () async {
      final stored = {'library_cache.v1': oldCache()};
      // A folder in the way of the file it writes.
      final full = Directory('${file.path}.tmp')..createSync();
      var (dm, prefs) = await app(stored);
      expect(dm.collections.all, hasLength(3));
      dm.app
        ..desktop = const DesktopRecord(id: 'd', name: 'PC', fp: 'ab')
        ..credentials = const Credentials('a', 'b')
        ..status = ConnStatus.connected
        ..api = _Api();
      final computer = ComputerLibrary(app: dm.app, downloads: dm);
      addTearDown(computer.dispose);
      await computer.load();
      await pumpEventQueue();
      expect(computer.docs, isNotEmpty);
      // Closed now, they are taken over at the next start.
      expect(prefs.getString('library_cache.v1'), oldCache());
      expect(file.existsSync(), isFalse);

      full.deleteSync();
      await computer.load();
      await pumpEventQueue();
      expect(prefs.getString('library_cache.v1'), isNot(oldCache()));
      expect(shown(start()), shown(dm.collections));
    });

    test('saved after all when the app leaves the screen', () async {
      final full = Directory('${file.path}.tmp')..createSync();
      final (dm, _) = await app({'library_cache.v1': oldCache()});
      full.deleteSync();
      dm.didChangeAppLifecycleState(AppLifecycleState.paused);
      expect(shown(start()).keys, ['Sci-fi', 'Holiday', 'Empty']);
    });

    test('also beside a library file that cannot be read', () async {
      File('${dir.path}/phone_library.json').writeAsBytesSync([0xff, 0xfe]);
      final (dm, _) = await app({'library_cache.v1': oldCache()});
      expect(shown(dm.collections).keys, ['Sci-fi', 'Holiday', 'Empty']);
    });

    test('a phone that had none never takes them over later', () async {
      var (dm, _) = await app({});
      expect(dm.collections.all, isEmpty);
      (dm, _) = await app({'library_cache.v1': oldCache()});
      expect(dm.collections.all, isEmpty);
    });
  });

  group('in the app', () {
    Future<Deps> open(WidgetTester t, ConnStatus status, {_Api? api}) async {
      t.view.physicalSize = const Size(1600, 2400);
      t.view.devicePixelRatio = 1;
      addTearDown(t.view.reset);
      final d = await makeDeps(status);
      if (api != null) d.app.api = api;
      await d.downloads.library.add(_doc);
      await t.pumpWidget(KotobaApp(deps: d));
      await t.pumpAndSettle();
      return d;
    }

    Future<void> tap(WidgetTester t, String key) async {
      await t.ensureVisible(find.byKey(Key(key)));
      await t.tap(find.byKey(Key(key)));
      await t.pumpAndSettle();
    }

    testWidgets('offline: made, filled, shown, renamed and removed', (t) async {
      final d = await open(t, ConnStatus.searching);
      final own = d.downloads.collections;
      await tap(t, 'book-more-doc-a');
      await tap(t, 'phone-book-collections');
      await t.enterText(
        find.byKey(const Key('new-collection-name')),
        'Holiday',
      );
      await t.pump();
      await tap(t, 'create-collection');
      expect(own.all.single.bookIds, {'doc-a'});
      await tap(t, 'collections-done');
      final id = own.all.single.id;
      expect(find.text('Holiday  1'), findsOneWidget);

      await tap(t, 'manage-collections-chip');
      await t.tap(find.byTooltip('Rename Holiday'));
      await t.pumpAndSettle();
      await t.enterText(find.byKey(const Key('rename-collection')), 'Summer');
      await t.pump();
      await t.tap(find.text('Rename'));
      await t.pumpAndSettle();
      expect(own.all.single.name, 'Summer');
      await tap(t, 'collections-done');
      // The open shelf goes with its collection, its book doesn't.
      await tap(t, 'shelf-c:$id');
      expect(find.text('Alpha'), findsWidgets);
      await tap(t, 'manage-collections-chip');
      await t.tap(find.byTooltip('Remove Summer'));
      await t.pumpAndSettle();
      await tap(t, 'confirm-delete-collection-go');
      await tap(t, 'collections-done');
      expect(own.all, isEmpty);
      expect(find.byKey(Key('shelf-c:$id')), findsNothing);
      expect(find.text('Alpha'), findsWidgets);
    });

    testWidgets('a book taken off the phone keeps its collections, unseen '
        'until it is back', (t) async {
      final d = await open(t, ConnStatus.searching);
      d.downloads.collections.create('Holiday', books: ['doc-a', 'doc-x']);
      await d.downloads.library.add(
        DocSummary.fromJson({..._doc.toJson(), 'id': 'doc-b'}),
      );
      await t.pumpAndSettle();
      expect(find.text('Holiday  1'), findsOneWidget);
      await d.downloads.library.remove('doc-a');
      await t.pumpAndSettle();
      expect(find.text('Holiday  0'), findsOneWidget);
      expect(d.downloads.collections.all.single.bookIds, {'doc-a', 'doc-x'});
      await d.downloads.library.add(_doc);
      await t.pumpAndSettle();
      expect(find.text('Holiday  1'), findsOneWidget);
    });

    testWidgets('only the import reads the computer\'s collections', (t) async {
      final api = _Api()
        ..collections = [
          theirs('Holiday', {'doc-a'}),
        ];
      final d = await open(t, ConnStatus.connected, api: api);
      await d.app.desktopStore.saveCachedLibrary('');
      d.app.bumpLibrary();
      await t.pumpAndSettle();
      expect(api.asked, 0);
      expect(d.downloads.collections.all, isEmpty);
      await tap(t, 'manage-collections-chip');
      await tap(t, 'import-collections');
      expect(find.text('Imported 1 collection'), findsOneWidget);
      expect(d.downloads.collections.all.single.bookIds, {'doc-a'});
      await tap(t, 'import-collections');
      expect(find.textContaining('Nothing new'), findsOneWidget);
      api.collections = [];
      await tap(t, 'import-collections');
      expect(find.text('Your computer has no collections'), findsOneWidget);
      expect(d.downloads.collections.all, hasLength(1));
    });

    testWidgets('a computer out of reach: the import says so', (t) async {
      final d = await open(t, ConnStatus.connected, api: _Api());
      d.downloads.collections.create('Mine');
      await t.pumpAndSettle();
      await tap(t, 'manage-collections-chip');
      await tap(t, 'import-collections');
      expect(
        find.textContaining("Couldn't reach your computer"),
        findsOneWidget,
      );
      expect(d.downloads.collections.all.single.name, 'Mine');
      // It can be tried again.
      expect(
        t.widget<ListTile>(find.byKey(const Key('import-collections'))).enabled,
        isTrue,
      );
      // It is looking for the computer now.
      await t.pumpWidget(const SizedBox());
      d.app.dispose();
    });

    testWidgets('with many collections, what the sheet says is in sight', (
      t,
    ) async {
      final api = _Api()
        ..collections = [for (var i = 0; i < 30; i++) theirs('Theirs $i')];
      final d = await open(t, ConnStatus.connected, api: api);
      final own = d.downloads.collections;
      own.create('Mine');
      await t.pumpAndSettle();
      await tap(t, 'manage-collections-chip');
      t.view.physicalSize = const Size(411, 890); // a phone, upright
      await t.pumpAndSettle();
      final said = find.byKey(const Key('collections-said')).hitTestable();
      await tap(t, 'import-collections');
      expect(own.all, hasLength(31));
      expect(said, findsOneWidget);

      await t.ensureVisible(find.byTooltip('Rename Mine'));
      await t.tap(find.byTooltip('Rename Mine'));
      await t.pumpAndSettle();
      await t.enterText(find.byKey(const Key('rename-collection')), 'theirs 1');
      await t.pump();
      await t.tap(find.text('Rename'));
      await t.pumpAndSettle();
      expect(said, findsOneWidget);
      expect(
        find.text('You already have a collection called “theirs 1”.'),
        findsOneWidget,
      );
    });

    testWidgets('with no connection the computer is not asked', (t) async {
      final d = await open(t, ConnStatus.searching);
      d.app
        ..desktop = null
        ..credentials = null;
      final computer = ComputerLibrary(app: d.app, downloads: d.downloads);
      await expectLater(
        computer.readCollections(),
        throwsA(isA<SocketException>()),
      );
      computer.dispose();
    });

    testWidgets('no computer paired: nothing to import from', (t) async {
      final d = await open(t, ConnStatus.searching);
      d.app
        ..desktop = null
        ..credentials = null;
      await tap(t, 'manage-collections-chip');
      expect(find.byKey(const Key('import-collections')), findsNothing);
    });
  });
}
