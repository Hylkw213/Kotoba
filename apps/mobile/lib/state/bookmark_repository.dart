import 'dart:async';
import 'dart:math';

import 'package:flutter/foundation.dart';

import '../player/logic/bookmark_anchor.dart';
import '../player/logic/bookmark_sync.dart';
import '../protocol/bookmark.dart';
import '../protocol/kotoba_api.dart';
import '../protocol/models.dart' show ApiException;
import '../storage/bookmark_store.dart';
import 'local_books.dart';

/// The phone's bookmarks and notes: always usable offline, synced with the
/// desktop whenever it is connected.
///
/// Every change is written to [store] first and marked dirty; [sync] then
/// pushes dirty bookmarks (and tombstones for deleted ones) and pulls what
/// the desktop changed since the last sync (`updated_since`). Last write wins
/// on `updated_at` ([mergeRemote]). Shaped like the pending position sync
/// (`PositionSyncer`): nothing is lost while offline, and a failed push is
/// retried by the next [sync].
class BookmarkRepository extends ChangeNotifier {
  BookmarkRepository({
    required this.store,
    required this.api,
    this.onTransportError,
    DateTime Function()? now,
    String Function()? newId,
  }) : _now = now ?? DateTime.now,
       _newId = newId ?? _uuid4 {
    _all = store.load();
  }

  final BookmarkStore store;

  /// The connected api, or null when offline.
  final KotobaApi? Function() api;
  final void Function(Object error)? onTransportError;
  final DateTime Function() _now;
  final String Function() _newId;

  late List<PhoneBookmark> _all;
  String _stamp() => _now().toUtc().toIso8601String();

  /// The live bookmarks of [docId] in book order.
  List<PhoneBookmark> forDoc(String docId) => [
    for (final b in _all)
      if (b.docId == docId && !b.isDeleted) b,
  ]..sort(compareByPosition);

  int countFor(String docId) =>
      _all.where((b) => b.docId == docId && !b.isDeleted).length;

  /// Whether anything is waiting to reach the desktop.
  bool get hasPending => _all.any(_toSend);

  /// The computer doesn't know the phone's own books.
  static bool _toSend(PhoneBookmark b) => b.dirty && !LocalBooks.owns(b.docId);

  /// Bookmarks the sentence at [anchor]; the same spot twice gives back the
  /// existing bookmark.
  PhoneBookmark add(
    String docId,
    BookmarkAnchor anchor, {
    String? chapterTitle,
    String? note,
    String? endSentenceId,
  }) {
    for (final b in _all) {
      if (b.docId == docId &&
          !b.isDeleted &&
          b.sentenceId == anchor.sentenceId &&
          b.endSentenceId == endSentenceId) {
        return b;
      }
    }
    final stamp = _stamp();
    final b = PhoneBookmark(
      id: _newId(),
      docId: docId,
      sentenceId: anchor.sentenceId,
      endSentenceId: endSentenceId,
      offsetS: anchor.offsetS,
      quote: anchor.quote,
      chapterTitle: chapterTitle,
      note: (note ?? '').trim().isEmpty ? null : note!.trim(),
      createdAt: stamp,
      updatedAt: stamp,
      dirty: true,
    );
    _all = [..._all, b];
    _changed();
    return b;
  }

  /// Sets (or, when blank, clears) a bookmark's note.
  void setNote(String id, String note) {
    final t = note.trim();
    _replace(
      id,
      (b) => t.isEmpty
          ? b.copyWith(clearNote: true, updatedAt: _stamp(), dirty: true)
          : b.copyWith(note: t, updatedAt: _stamp(), dirty: true),
    );
  }

  /// Forgets the bookmarks of a book of this phone alone.
  void removeBook(String docId) {
    _all = [
      for (final b in _all)
        if (b.docId != docId) b,
    ];
    _changed();
  }

  /// Deletes a bookmark (kept as a tombstone until the desktop knows).
  void remove(String id) {
    final stamp = _stamp();
    _replace(
      id,
      (b) => b.copyWith(deletedAt: stamp, updatedAt: stamp, dirty: true),
    );
  }

  /// Undoes [remove]: [b] (as it was before) comes back, newer than the
  /// delete so the desktop revives it too, even if the delete already
  /// reached it.
  void restore(PhoneBookmark b) {
    final back = b.copyWith(
      clearDeleted: true,
      updatedAt: _stamp(),
      dirty: true,
    );
    final i = _all.indexWhere((x) => x.id == b.id);
    _all = i < 0 ? [..._all, back] : ([..._all]..[i] = back);
    _changed();
  }

  void _replace(String id, PhoneBookmark Function(PhoneBookmark) f) {
    final i = _all.indexWhere((b) => b.id == id);
    if (i < 0) return;
    _all = [..._all]..[i] = f(_all[i]);
    _changed();
  }

  void _changed() {
    unawaited(store.save(_all));
    notifyListeners();
    unawaited(sync());
  }

  /// Pushes pending changes, then pulls the desktop's. Does nothing offline;
  /// safe to call at any time (calls made while one runs fold into it).
  Future<void> sync() {
    if (_busy) {
      _again = true;
      return _running!;
    }
    _busy = true;
    return _running = _syncLoop();
  }

  bool _busy = false;
  bool _again = false;
  Future<void>? _running;

  Future<void> _syncLoop() async {
    try {
      do {
        _again = false;
        if (api() == null) return;
        if (!await _push()) return;
        if (!await _pull()) return;
      } while (_again);
    } finally {
      _busy = false;
    }
  }

  /// False when it should stop (offline or the desktop refused us).
  Future<bool> _push() async {
    for (final b in _all.where(_toSend).toList()) {
      final a = api();
      if (a == null) return false;
      try {
        if (b.isDeleted) {
          await a.deleteBookmark(b.id, deletedAt: b.deletedAt);
          _settle(b, null);
        } else {
          _settle(b, await a.putBookmark(b));
        }
      } on ApiException catch (e) {
        if (e.notFound) {
          // The book is gone from the desktop: retrying won't help.
          _settle(b, null);
        } else if (e.status == 400 || e.status == 409 || e.status == 422) {
          // Refused, maybe by a bug or version mismatch: keep the user's
          // bookmark (still dirty) and go on with the others; the next sync
          // tries it again.
          continue;
        } else {
          if (e.unauthorized) onTransportError?.call(e);
          return false;
        }
      } catch (e) {
        onTransportError?.call(e);
        return false;
      }
    }
    return true;
  }

  /// [pushed] reached the desktop, which now holds [stored] (null: drop it).
  /// A change made while the request was in flight stays dirty.
  void _settle(PhoneBookmark pushed, PhoneBookmark? stored) {
    final i = _all.indexWhere((b) => b.id == pushed.id);
    if (i < 0 || _all[i].updatedAt != pushed.updatedAt) return;
    _all = [..._all];
    if (stored == null || stored.isDeleted) {
      _all.removeAt(i);
    } else {
      _all[i] = stored;
    }
    unawaited(store.save(_all));
    notifyListeners();
  }

  /// Bumped by [clear]: a pull that started before it must not write back.
  int _gen = 0;

  Future<bool> _pull() async {
    final a = api();
    if (a == null) return false;
    final gen = _gen;
    try {
      final remote = await a.listBookmarks(updatedSince: store.cursor);
      if (gen != _gen) return false; // cleared meanwhile: drop the answer
      _all = mergeRemote(_all, remote);
      await store.save(_all);
      if (gen != _gen) {
        // Our save may have landed after clear()'s.
        await store.clear();
        if (_all.isNotEmpty) await store.save(_all);
        return false;
      }
      await store.saveCursor(nextCursor(store.cursor, remote));
      notifyListeners();
      return true;
    } on ApiException catch (e) {
      if (e.unauthorized) onTransportError?.call(e);
      return false;
    } catch (e) {
      onTransportError?.call(e);
      return false;
    }
  }

  /// Drops the bookmarks of the computer's books (the pairing they belonged
  /// to is gone).
  Future<void> clear() async {
    _gen++;
    _all = [
      for (final b in _all)
        if (LocalBooks.owns(b.docId)) b,
    ];
    await store.clear();
    if (_all.isNotEmpty) await store.save(_all);
    notifyListeners();
  }
}

String _uuid4() {
  final r = Random.secure();
  final b = List<int>.generate(16, (_) => r.nextInt(256));
  b[6] = (b[6] & 0x0f) | 0x40;
  b[8] = (b[8] & 0x3f) | 0x80;
  String h(int i) => b[i].toRadixString(16).padLeft(2, '0');
  return '${h(0)}${h(1)}${h(2)}${h(3)}-${h(4)}${h(5)}-${h(6)}${h(7)}-'
      '${h(8)}${h(9)}-${h(10)}${h(11)}${h(12)}${h(13)}${h(14)}${h(15)}';
}
