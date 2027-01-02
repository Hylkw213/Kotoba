import 'dart:async';

import 'package:flutter/foundation.dart';

import '../logic/coalescing_runner.dart';
import '../player/logic/listening_session.dart';
import '../protocol/kotoba_api.dart';
import '../protocol/listening_session.dart';
import '../protocol/models.dart' show ApiException;
import '../storage/listening_store.dart';
import 'local_books.dart';

/// The phone's listening sessions: always recorded, even offline, and sent to
/// the desktop whenever it is connected. Shaped like `BookmarkRepository`:
/// every change is written to [store] first and marked dirty; [sync] pushes
/// the dirty ones. The desktop upserts by session id, so a retry or a
/// session that grew after an earlier push never double counts.
class ListeningRepository extends ChangeNotifier {
  ListeningRepository({
    required this.store,
    required this.api,
    this.onTransportError,
    this.onPhone,
    DateTime Function()? now,
  }) : _now = now ?? DateTime.now {
    _all = pruneSessions(store.load(), _now());
  }

  final ListeningStore store;

  /// The connected api, or null when offline.
  final KotobaApi? Function() api;
  final void Function(Object error)? onTransportError;

  /// Whether a book is in this phone's own Library.
  final bool Function(String docId)? onPhone;
  final DateTime Function() _now;

  late List<PhoneSession> _all;

  /// Today / this week on this phone.
  ListeningSummary get summary => summarize(_all, _now());

  bool get hasPending => _all.any((s) => s.dirty);

  /// Records (or replaces: same id) a session and tries to send it.
  void record(PhoneSession s) {
    // Counts here, but the computer doesn't know the phone's own books.
    if (LocalBooks.owns(s.docId)) s = s.copyWith(dirty: false);
    final i = _all.indexWhere((x) => x.id == s.id);
    _all = [..._all];
    if (i < 0) {
      _all.add(s);
    } else {
      _all[i] = s;
    }
    unawaited(store.save(_all));
    notifyListeners();
    unawaited(sync());
  }

  /// Pushes pending sessions. Does nothing offline; calls made while one
  /// runs fold into it.
  Future<void> sync() => _sync.run();

  late final _sync = CoalescingRunner(_push);

  /// False when it should stop (offline or the desktop refused us).
  Future<bool> _push() async {
    final gone = <String>{};
    for (final s in _all.where((s) => s.dirty).toList()) {
      if (gone.contains(s.docId)) continue;
      final a = api();
      if (a == null) return false;
      try {
        await a.postListeningSession(s);
        _settle(s);
      } on ApiException catch (e) {
        if (e.notFound && _mayComeBack(s)) {
          gone.add(s.docId);
        } else if (e.notFound ||
            e.status == 400 ||
            e.status == 409 ||
            e.status == 422) {
          _settle(s); // the book is gone or it is refused: retrying won't help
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

  /// The desktop can take the book out of its Trash again, like its
  /// bookmarks: [s] waits for that, but not for good.
  bool _mayComeBack(PhoneSession s) =>
      (onPhone?.call(s.docId) ?? false) &&
      s.started.isAfter(_now().subtract(const Duration(days: 30)));

  /// [pushed] reached the desktop. A session that grew while the request was
  /// in flight stays dirty.
  void _settle(PhoneSession pushed) {
    final i = _all.indexWhere((s) => s.id == pushed.id);
    if (i < 0 || _all[i].endedAt != pushed.endedAt) return;
    _all = [..._all];
    _all[i] = _all[i].copyWith(dirty: false);
    _all = pruneSessions(_all, _now());
    unawaited(store.save(_all));
    notifyListeners();
  }

  /// The pairing is gone: forgets the listening to the computer's books.
  Future<void> clearComputer() async {
    _all = [
      for (final s in _all)
        if (LocalBooks.owns(s.docId)) s,
    ];
    await store.save(_all);
    notifyListeners();
  }

  /// "Clear listening history": forgets every session.
  Future<void> clear() async {
    _all = [];
    await store.clear();
    notifyListeners();
  }
}
