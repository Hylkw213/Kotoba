import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:kotoba_companion/app.dart';
import 'package:kotoba_companion/player/bookmark_button.dart';
import 'package:kotoba_companion/player/logic/bookmark_anchor.dart';
import 'package:kotoba_companion/player/logic/bookmark_sync.dart';
import 'package:kotoba_companion/player/logic/read_along.dart';
import 'package:kotoba_companion/player/logic/timeline_map.dart';
import 'package:kotoba_companion/player/player_host.dart';
import 'package:kotoba_companion/player/player_store.dart';
import 'package:kotoba_companion/protocol/bookmark.dart';
import 'package:kotoba_companion/protocol/kotoba_api.dart';
import 'package:kotoba_companion/protocol/models.dart';
import 'package:kotoba_companion/protocol/text_models.dart';
import 'package:kotoba_companion/player/bookmarks_section.dart';
import 'package:kotoba_companion/state/app_state.dart' show ConnStatus;
import 'package:kotoba_companion/state/bookmark_repository.dart';
import 'package:kotoba_companion/storage/bookmark_store.dart';
import 'package:kotoba_companion/widgets/bookmark_note_sheet.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'history_test.dart' show doc;
import 'player_test.dart' show FakeBackend, makeController;
import 'widget_test.dart' show makeDeps;

PhoneBookmark bm(
  String id, {
  String sentence = 'b0:s0',
  String updated = '2026-11-29T10:00:00.000Z',
  bool dirty = false,
  String? note,
  String? deleted,
  String doc = 'd1',
}) => PhoneBookmark(
  id: id,
  docId: doc,
  sentenceId: sentence,
  createdAt: '2026-11-29T09:00:00.000Z',
  updatedAt: updated,
  note: note,
  deletedAt: deleted,
  dirty: dirty,
);

/// The desktop's bookmark endpoints, with its last-write-wins rules.
class DesktopApi extends KotobaApi {
  DesktopApi() : super();
  final Map<String, PhoneBookmark> rows = {};
  bool down = false;
  int puts = 0, deletes = 0, lists = 0;

  /// When set, putBookmark throws it.
  Object? putError;

  /// When set, listBookmarks waits for it (after reading the rows).
  Completer<void>? listGate;

  @override
  Future<PhoneBookmark> putBookmark(PhoneBookmark b) async {
    if (down) throw const FormatException('offline');
    puts++;
    if (putError != null) throw putError!;
    final cur = rows[b.id];
    if (cur != null && !b.updated.isAfter(cur.updated)) return cur;
    return rows[b.id] = PhoneBookmark(
      id: b.id,
      docId: b.docId,
      sentenceId: b.sentenceId,
      createdAt: b.createdAt,
      updatedAt: b.updatedAt,
      quote: b.quote.isEmpty ? 'From the desktop.' : b.quote,
      note: b.note,
    );
  }

  @override
  Future<void> deleteBookmark(String id, {String? deletedAt}) async {
    if (down) throw const FormatException('offline');
    deletes++;
    final cur = rows[id];
    if (cur == null) return;
    rows[id] = PhoneBookmark(
      id: cur.id,
      docId: cur.docId,
      sentenceId: cur.sentenceId,
      createdAt: cur.createdAt,
      updatedAt: deletedAt ?? cur.updatedAt,
      quote: cur.quote,
      deletedAt: deletedAt ?? cur.updatedAt,
    );
  }

  @override
  Future<List<PhoneBookmark>> listBookmarks({String? updatedSince}) async {
    if (down) throw const FormatException('offline');
    lists++;
    final since = updatedSince == null ? null : DateTime.parse(updatedSince);
    final out = [
      for (final b in rows.values)
        if (since == null || b.updated.isAfter(since)) b,
    ];
    await listGate?.future;
    return out;
  }
}

void main() {
  group('mergeRemote (last write wins)', () {
    test('adds unknown, ignores unknown tombstones', () {
      final out = mergeRemote([], [
        bm('a'),
        bm('gone', deleted: '2026-11-29T10:00:00.000Z'),
      ]);
      expect(out.map((b) => b.id), ['a']);
    });
    test('a newer remote replaces a clean local; an older one does not', () {
      final local = [bm('a', note: 'old')];
      final newer = mergeRemote(local, [
        bm('a', note: 'new', updated: '2026-11-29T11:00:00.000Z'),
      ]);
      expect(newer.single.note, 'new');
      final older = mergeRemote(newer, [
        bm('a', note: 'ancient', updated: '2026-11-29T08:00:00.000Z'),
      ]);
      expect(older.single.note, 'new');
    });
    test('a pending local edit survives an older remote, loses to a newer', () {
      final local = [bm('a', note: 'mine', dirty: true)];
      expect(
        mergeRemote(local, [
          bm('a', note: 'theirs', updated: '2026-11-29T09:30:00.000Z'),
        ]).single.note,
        'mine',
      );
      final out = mergeRemote(local, [
        bm('a', note: 'theirs', updated: '2026-11-29T12:00:00.000Z'),
      ]).single;
      expect(out.note, 'theirs');
      expect(out.dirty, isFalse);
    });
    test('a remote tombstone removes, unless a newer local edit exists', () {
      expect(
        mergeRemote(
          [bm('a')],
          [bm('a', updated: '2026-11-29T11:00:00.000Z', deleted: 'x')],
        ),
        isEmpty,
      );
      expect(
        mergeRemote(
          [bm('a', dirty: true, updated: '2026-11-29T12:00:00.000Z')],
          [bm('a', updated: '2026-11-29T11:00:00.000Z', deleted: 'x')],
        ),
        hasLength(1),
      );
    });
    test('compares instants, not text formats', () {
      final out = mergeRemote(
        [bm('a', note: 'mine', dirty: true, updated: '2026-11-29T10:00:00Z')],
        [bm('a', updated: '2026-11-29T10:00:00.000000+00:00', note: 'same')],
      );
      expect(out.single.note, 'mine'); // equal stamps: ours is still pending
    });
    test('cursor is the newest remote stamp; book order is positional', () {
      expect(
        nextCursor('2026-11-29T09:00:00Z', [bm('a'), bm('b')]),
        '2026-11-29T10:00:00.000Z',
      );
      expect(
        nextCursor('2026-11-30T00:00:00Z', [bm('a')]),
        '2026-11-30T00:00:00Z',
      );
      final sorted = [bm('x', sentence: 'b10:s0'), bm('y', sentence: 'b2:s5')]
        ..sort(compareByPosition);
      expect(sorted.map((b) => b.id), ['y', 'x']);
    });
  });

  group('cursor from the desktop stamp', () {
    PhoneBookmark withStamp(String id, String updated, String? synced) =>
        PhoneBookmark(
          id: id,
          docId: 'd1',
          sentenceId: 'b0:s0',
          createdAt: updated,
          updatedAt: updated,
          syncedAt: synced,
        );

    test('parses synced_at, null from an older desktop', () {
      final j = {
        'id': 'a',
        'document_id': 'd1',
        'sentence_id': 'b0:s0',
        'created_at': '2026-11-29T10:00:00Z',
        'updated_at': '2026-11-29T10:00:00Z',
      };
      expect(PhoneBookmark.fromApi(j).syncedAt, isNull);
      final b = PhoneBookmark.fromApi({
        ...j,
        'synced_at': '2026-11-29T10:00:05.123456Z',
      });
      expect(b.syncedAt, '2026-11-29T10:00:05.123456Z');
      expect(PhoneBookmark.fromJson(b.toJson()).syncedAt, b.syncedAt);
    });

    test('a phone-future updated_at does not push the cursor ahead', () {
      // The phone's clock is a day fast: its edit is stamped tomorrow, but
      // the desktop stored it just now.
      final phoneEdit = withStamp(
        'a',
        '2026-11-30T10:00:00Z',
        '2026-11-29T10:00:00.000000Z',
      );
      final cursor = nextCursor(null, [phoneEdit]);
      expect(cursor, '2026-11-29T10:00:00.000000Z');
      // A desktop edit made afterwards is stamped later than the cursor, so
      // `synced_at >= cursor` still returns it.
      final laterDesktopEdit = withStamp(
        'b',
        '2026-11-29T10:05:00Z',
        '2026-11-29T10:05:00.000000Z',
      );
      expect(
        DateTime.parse(
          laterDesktopEdit.syncedAt!,
        ).isAfter(DateTime.parse(cursor!)),
        isTrue,
      );
      expect(nextCursor(cursor, [laterDesktopEdit]), laterDesktopEdit.syncedAt);
    });

    test('falls back to updated_at without synced_at', () {
      expect(
        nextCursor(null, [withStamp('a', '2026-11-29T10:00:00Z', null)]),
        '2026-11-29T10:00:00Z',
      );
    });

    test('inclusive re-delivery is idempotent', () {
      final row = withStamp(
        'a',
        '2026-11-29T10:00:00Z',
        '2026-11-29T10:00:01Z',
      );
      final once = mergeRemote([], [row]);
      final twice = mergeRemote(once, [row]);
      expect(twice, hasLength(1));
      expect(twice.single.updatedAt, row.updatedAt);
      expect(twice.single.dirty, isFalse);
      // A pending local edit stamped the same instant survives a re-delivery.
      final pending = [once.single.copyWith(note: 'mine', dirty: true)];
      final again = mergeRemote(pending, [row]);
      expect(again.single.note, 'mine');
      expect(again.single.dirty, isTrue);
    });
  });

  group('anchorAt', () {
    final map = TimelineMap(
      const Timeline(
        exportId: 'e',
        docId: 'd1',
        durationMs: 10000,
        chapters: [],
        segments: [TimelineSegment('c1', 'b0:s0', 0, 6000)],
      ),
    );
    test('the chunk start without text', () {
      final a = anchorAt(map, 2500)!;
      expect(a.sentenceId, 'b0:s0');
      expect(a.offsetS, 2.5);
      expect(a.quote, '');
      expect(anchorAt(null, 0), isNull);
    });
    test('the sentence under the playhead when text and words are known', () {
      const text = 'First one. Second one.';
      final index = ReadAlongIndex([
        const TextChunk(
          id: 'c1',
          index: 0,
          text: text,
          sentenceIds: ['b0:s0', 'b0:s1'],
        ),
      ]);
      // Word timings: the second sentence's words start at 3 s.
      const words = [
        ChunkWord(0, 1, 0, 5),
        ChunkWord(1, 2, 6, 9),
        ChunkWord(3, 4, 11, 17),
        ChunkWord(4, 5, 18, 21),
      ];
      expect(
        anchorAt(map, 500, index: index, words: words)!.sentenceId,
        'b0:s0',
      );
      final second = anchorAt(map, 3500, index: index, words: words)!;
      expect(second.sentenceId, 'b0:s1');
      expect(second.quote, 'Second one.');
    });
  });

  group('BookmarkRepository', () {
    late SharedPreferences prefs;
    late DesktopApi api;
    late bool connected;
    late List<Object> transportErrors;
    var n = 0;
    var clock = DateTime.utc(2026, 11, 29, 10);

    BookmarkRepository make() => BookmarkRepository(
      store: BookmarkStore(prefs),
      api: () => connected ? api : null,
      onTransportError: transportErrors.add,
      now: () => clock = clock.add(const Duration(seconds: 1)),
      newId: () => 'id-${++n}',
    );

    setUp(() async {
      SharedPreferences.setMockInitialValues({});
      prefs = await SharedPreferences.getInstance();
      api = DesktopApi();
      connected = false;
      transportErrors = [];
    });

    const here = BookmarkAnchor(
      sentenceId: 'b0:s1',
      offsetS: 1.5,
      quote: 'Hi.',
    );

    test('works offline, survives a restart, and syncs on connect', () async {
      final repo = make();
      final b = repo.add('d1', here, chapterTitle: 'One');
      repo.setNote(b.id, '  remember  ');
      expect(repo.forDoc('d1').single.note, 'remember');
      expect(repo.countFor('d1'), 1);
      expect(repo.hasPending, isTrue);
      expect(api.rows, isEmpty);

      final restarted = make();
      expect(restarted.forDoc('d1').single.note, 'remember');

      connected = true;
      await restarted.sync();
      expect(api.rows[b.id]!.note, 'remember');
      expect(restarted.hasPending, isFalse);
    });

    test('the same spot twice is one bookmark', () {
      final repo = make();
      final a = repo.add('d1', here);
      final b = repo.add('d1', here);
      expect(b.id, a.id);
      expect(repo.countFor('d1'), 1);
    });

    test('a delete syncs as a tombstone, then disappears', () async {
      connected = true;
      final repo = make();
      final b = repo.add('d1', here);
      await repo.sync();
      expect(api.rows, hasLength(1));
      repo.remove(b.id);
      expect(repo.forDoc('d1'), isEmpty);
      await repo.sync();
      expect(api.rows[b.id]!.isDeleted, isTrue);
      expect(repo.hasPending, isFalse);
    });

    test('Undo brings a deleted bookmark back, even after the delete '
        'reached the desktop', () async {
      connected = true;
      final repo = make();
      final b = repo.add('d1', here, chapterTitle: 'One');
      repo.setNote(b.id, 'keep me');
      await repo.sync();
      final before = repo.forDoc('d1').single;
      repo.remove(b.id);
      await repo.sync();
      expect(repo.forDoc('d1'), isEmpty);
      repo.restore(before);
      expect(repo.forDoc('d1').single.note, 'keep me');
      await repo.sync();
      expect(api.rows[b.id]!.isDeleted, isFalse);
      expect(repo.hasPending, isFalse);
    });

    test('a failed push stays queued and is retried', () async {
      connected = true;
      api.down = true;
      final repo = make();
      repo.add('d1', here);
      await repo.sync();
      expect(repo.hasPending, isTrue);
      expect(transportErrors, isNotEmpty);
      api.down = false;
      await repo.sync();
      expect(repo.hasPending, isFalse);
      expect(api.rows, hasLength(1));
    });

    test('pulls what the desktop added, edited and deleted', () async {
      connected = true;
      final repo = make();
      api.rows['r1'] = bm('r1', sentence: 'b3:s0', note: 'from desktop');
      await repo.sync();
      expect(repo.forDoc('d1').single.note, 'from desktop');
      api.rows['r1'] = bm(
        'r1',
        sentence: 'b3:s0',
        note: 'edited',
        updated: '2026-11-29T12:00:00.000Z',
      );
      await repo.sync();
      expect(repo.forDoc('d1').single.note, 'edited');
      api.rows['r1'] = bm(
        'r1',
        updated: '2026-11-29T13:00:00.000Z',
        deleted: '2026-11-29T13:00:00.000Z',
      );
      await repo.sync();
      expect(repo.forDoc('d1'), isEmpty);
    });

    test('a newer desktop edit beats an older pending one', () async {
      final repo = make();
      final b = repo.add('d1', here); // stamped around 10:00:01
      repo.setNote(b.id, 'phone');
      api.rows[b.id] = bm(
        b.id,
        sentence: 'b0:s1',
        note: 'desktop',
        updated: '2026-11-29T18:00:00.000Z',
      );
      connected = true;
      await repo.sync();
      expect(repo.forDoc('d1').single.note, 'desktop');
    });

    test('a pull that started before clear() does not write back', () async {
      api.rows['r1'] = bm('r1', note: 'from desktop');
      connected = true;
      final repo = make();
      api.listGate = Completer<void>();
      final sync = repo.sync();
      while (api.lists == 0) {
        await Future<void>.delayed(Duration.zero);
      }
      await repo.clear();
      api.listGate!.complete();
      await sync;
      expect(repo.forDoc('d1'), isEmpty);
      expect(make().forDoc('d1'), isEmpty);
      expect(BookmarkStore(prefs).cursor, isNull);
    });

    test('a refused push (400/409/422) keeps the bookmark, dirty', () async {
      final repo = make();
      final b = repo.add('d1', here);
      repo.add('d1', const BookmarkAnchor(sentenceId: 'b0:s5', offsetS: 0));
      connected = true;
      api.putError = ApiException(422, 'nope');
      await repo.sync();
      expect(repo.forDoc('d1'), hasLength(2));
      expect(repo.hasPending, isTrue);
      expect(api.puts, 2); // the second one was still tried
      // Once the desktop accepts it, it goes through.
      api.putError = null;
      await repo.sync();
      expect(repo.hasPending, isFalse);
      expect(api.rows[b.id], isNotNull);
    });

    test('a 404 on push (book gone) drops the bookmark', () async {
      final repo = make()..add('d1', here);
      connected = true;
      api.putError = ApiException(404, 'no such doc');
      await repo.sync();
      expect(repo.forDoc('d1'), isEmpty);
      expect(repo.hasPending, isFalse);
    });

    test('a 404 on push keeps the bookmark of a book the phone still has; it '
        'goes over once the computer has the book back', () async {
      var onPhone = true;
      final repo = BookmarkRepository(
        store: BookmarkStore(prefs),
        api: () => connected ? api : null,
        onPhone: (id) => id == 'd1' && onPhone,
      );
      final b = repo.add('d1', here);
      repo.setNote(b.id, 'mine');
      repo.add('d2', here); // not on the phone
      connected = true;
      api.putError = ApiException(404, 'no such doc');
      await repo.sync();
      expect(repo.forDoc('d1').single.note, 'mine');
      expect(repo.forDoc('d2'), isEmpty);
      api.putError = null;
      await repo.sync();
      expect(api.rows[b.id]!.note, 'mine');
      expect(repo.hasPending, isFalse);

      // Removed from the phone as well: nothing is left to keep it for.
      onPhone = false;
      api.putError = ApiException(404, 'no such doc');
      repo.setNote(b.id, 'again');
      await repo.sync();
      expect(repo.forDoc('d1'), isEmpty);
    });

    test('clear forgets everything', () async {
      final repo = make()..add('d1', here);
      await repo.clear();
      expect(repo.forDoc('d1'), isEmpty);
      expect(make().forDoc('d1'), isEmpty);
    });
  });

  group('UI', () {
    testWidgets('the book screen lists bookmarks with their notes', (t) async {
      t.view.physicalSize = const Size(1080, 2400);
      t.view.devicePixelRatio = 2.8125;
      addTearDown(t.view.reset);
      final base = await makeDeps(ConnStatus.connected);
      final prefs = await SharedPreferences.getInstance();
      final backend = FakeBackend();
      final repo = BookmarkRepository(
        store: BookmarkStore(prefs),
        api: () => null,
      );
      final host = PlayerHost(
        app: base.app,
        store: PlayerStore(prefs),
        backendFactory: () => backend,
        bookmarks: repo,
      );
      addTearDown(host.close);
      repo.add(
        'd1',
        const BookmarkAnchor(
          sentenceId: 'b0:s0',
          offsetS: 0,
          quote: 'Call me Ishmael.',
        ),
        note: 'famous',
      );
      final deps = Deps(
        app: base.app,
        downloads: base.downloads,
        uploads: base.uploads,
        tracker: base.tracker,
        player: host,
        child: const SizedBox(),
      );
      await t.pumpWidget(
        deps.wrap(
          MaterialApp(
            home: Scaffold(
              body: ListView(
                children: [
                  BookmarksSection(doc: doc('d1'), onJump: (_) async {}),
                ],
              ),
            ),
          ),
        ),
      );
      expect(find.text('Call me Ishmael.'), findsOneWidget);
      expect(find.text('famous'), findsOneWidget);
    });

    testWidgets('a note can be typed and saved with the phone on its side', (
      t,
    ) async {
      t.view.physicalSize = const Size(780, 360);
      t.view.devicePixelRatio = 1;
      t.view.viewInsets = const FakeViewPadding(bottom: 200); // the keyboard
      addTearDown(t.view.reset);
      SharedPreferences.setMockInitialValues({});
      final repo = BookmarkRepository(
        store: BookmarkStore(await SharedPreferences.getInstance()),
        api: () => null,
      );
      final b = repo.add(
        'd1',
        BookmarkAnchor(
          sentenceId: 'b0:s0',
          offsetS: 0,
          quote: 'Because of an hereditary recklessness. ' * 12,
        ),
      );
      await t.pumpWidget(const MaterialApp(home: Scaffold(body: Text('page'))));
      unawaited(showBookmarkNoteSheet(t.element(find.text('page')), repo, b));
      await t.pumpAndSettle();
      // The line being typed is above the keyboard; Save comes by scrolling.
      final field = find.byKey(const Key('note-field'));
      expect(t.getRect(field).top + 48, lessThanOrEqualTo(160));
      await t.enterText(field, 'mine');
      await t.pumpAndSettle();
      final save = find.byKey(const Key('note-save'));
      await t.ensureVisible(save);
      await t.pumpAndSettle();
      expect(t.getRect(save).bottom, lessThanOrEqualTo(160));
      await t.tap(save);
      await t.pumpAndSettle();
      expect(repo.forDoc('d1').single.note, 'mine');
    });

    testWidgets('the Bookmark chip saves at the playing sentence', (t) async {
      t.view.physicalSize = const Size(1080, 2400);
      t.view.devicePixelRatio = 2.8125;
      addTearDown(t.view.reset);
      final base = await makeDeps(ConnStatus.connected);
      final prefs = await SharedPreferences.getInstance();
      final repo = BookmarkRepository(
        store: BookmarkStore(prefs),
        api: () => null,
      );
      final host = PlayerHost(
        app: base.app,
        store: PlayerStore(prefs),
        backendFactory: FakeBackend.new,
        bookmarks: repo,
      );
      addTearDown(host.close);
      final backend = FakeBackend();
      final c = await makeController(backend);
      backend.emitPosition(6000);
      await t.pumpWidget(
        Deps(
          app: base.app,
          downloads: base.downloads,
          uploads: base.uploads,
          tracker: base.tracker,
          player: host,
          child: MaterialApp(
            home: Scaffold(body: BookmarkButton(controller: c)),
          ),
        ),
      );
      await t.tap(find.byKey(const Key('bookmark')));
      await t.pump();
      await t.pump(const Duration(milliseconds: 500));
      final saved = repo.forDoc('d1').single;
      expect(saved.sentenceId, 's2'); // the chunk playing at 6 s
      expect(saved.offsetS, closeTo(1.0, 0.01));
      expect(find.text('Bookmark saved'), findsOneWidget);
      await t.tap(find.text('Add note'));
      await t.pumpAndSettle();
      await t.enterText(find.byKey(const Key('note-field')), 'good bit');
      await t.tap(find.byKey(const Key('note-save')));
      await t.pumpAndSettle();
      expect(repo.forDoc('d1').single.note, 'good bit');
    });

    testWidgets('the saved snackbar goes away and never covers the chip', (
      t,
    ) async {
      t.view.physicalSize = const Size(1080, 2400);
      t.view.devicePixelRatio = 2.8125;
      addTearDown(t.view.reset);
      final base = await makeDeps(ConnStatus.connected);
      final prefs = await SharedPreferences.getInstance();
      final repo = BookmarkRepository(
        store: BookmarkStore(prefs),
        api: () => null,
      );
      final host = PlayerHost(
        app: base.app,
        store: PlayerStore(prefs),
        backendFactory: FakeBackend.new,
        bookmarks: repo,
      );
      addTearDown(host.close);
      final backend = FakeBackend();
      final c = await makeController(backend);
      backend.emitPosition(6000);
      await t.pumpWidget(
        Deps(
          app: base.app,
          downloads: base.downloads,
          uploads: base.uploads,
          tracker: base.tracker,
          player: host,
          child: MaterialApp(
            home: Scaffold(
              body: Align(
                alignment: Alignment.bottomCenter,
                child: BookmarkButton(controller: c),
              ),
            ),
          ),
        ),
      );
      await t.tap(find.byKey(const Key('bookmark')));
      await t.pump();
      await t.pump(const Duration(milliseconds: 500));
      expect(find.text('Bookmark saved'), findsOneWidget);
      final snack = t.getRect(
        find
            .descendant(
              of: find.byType(SnackBar),
              matching: find.byType(Material),
            )
            .first,
      );
      expect(
        snack.contains(t.getCenter(find.byKey(const Key('bookmark')))),
        isFalse,
      );
      // Tapping the chip again hits the chip, not the snackbar.
      await t.tap(find.byKey(const Key('bookmark')));
      await t.pump(const Duration(milliseconds: 500));
      expect(repo.forDoc('d1'), hasLength(1)); // same spot: still one
      // It dismisses itself (an action would otherwise keep it forever).
      for (var i = 0; i < 12; i++) {
        await t.pump(const Duration(seconds: 1));
      }
      expect(find.text('Bookmark saved'), findsNothing);
    });

    testWidgets('the host pulls bookmarks every minute while connected', (
      t,
    ) async {
      final base = await makeDeps(ConnStatus.connected);
      final prefs = await SharedPreferences.getInstance();
      final desk = DesktopApi();
      final repo = BookmarkRepository(
        store: BookmarkStore(prefs),
        api: () => desk,
      );
      final host = PlayerHost(
        app: base.app,
        store: PlayerStore(prefs),
        backendFactory: FakeBackend.new,
        bookmarks: repo,
      );
      host.attachLifecycle();
      await t.pump();
      final before = desk.lists;
      desk.rows['r1'] = bm('r1');
      await t.pump(const Duration(seconds: 61));
      expect(desk.lists, greaterThan(before));
      expect(repo.forDoc('d1').map((b) => b.id), ['r1']);
      // Backgrounded: no polling.
      host.didChangeAppLifecycleState(AppLifecycleState.paused);
      final paused = desk.lists;
      await t.pump(const Duration(seconds: 125));
      expect(desk.lists, paused);
      host.dispose(); // stops the timer
    });
  });
}

extension on Deps {
  Widget wrap(Widget child) => Deps(
    app: app,
    downloads: downloads,
    uploads: uploads,
    tracker: tracker,
    player: player,
    child: child,
  );
}
