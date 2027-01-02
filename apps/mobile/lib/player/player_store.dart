import 'dart:async';
import 'dart:convert';
import 'dart:math' as math;

import 'package:shared_preferences/shared_preferences.dart';

import '../logic/coalescing_runner.dart';
import '../protocol/kotoba_api.dart';
import '../protocol/models.dart';
import '../storage/download.dart';
import 'logic/phone_clock.dart';
import 'logic/sync_decision.dart';
import 'logic/timeline_map.dart';

class SavedPosition {
  const SavedPosition(
    this.ms,
    this.updatedAt, {
    this.sentenceId,
    this.offsetS = 0,
    this.said,
  });
  final int ms;
  final DateTime updatedAt;

  /// Where in the text [ms] was (a streamed book): its timeline is built
  /// from estimates until the real durations arrive, so the same number of
  /// milliseconds points elsewhere later. Null for files (fixed timeline).
  final String? sentenceId;

  /// Seconds into [sentenceId]'s chunk, as the desktop stores positions.
  final double offsetS;

  /// The sentence being read there, when that isn't [sentenceId]: the rest of
  /// one that began in an earlier chunk.
  final String? said;

  /// [ms] mapped onto [map] through [sentenceId] when known (what follows it
  /// when that part is skipped now); [ms] otherwise.
  int msOn(TimelineMap? map) {
    final sid = sentenceId;
    if (sid == null || map == null) return ms;
    return map.msForSentenceOrNext(sid, offsetS) ?? ms;
  }
}

/// Local persistence: position + speed per exportId, pending desktop syncs.
/// A book's place in the text is under [bookId] whichever copy of it played.
class PlayerStore {
  PlayerStore(this._prefs);
  final SharedPreferences _prefs;

  SavedPosition? position(String exportId) {
    final raw = _prefs.getString('player.pos.$exportId');
    if (raw == null) return null;
    try {
      final j = jsonDecode(raw) as Map<String, dynamic>;
      return SavedPosition(
        (j['ms'] as num).toInt(),
        DateTime.fromMillisecondsSinceEpoch((j['at'] as num).toInt()),
        sentenceId: j['sid'] as String?,
        offsetS: (j['off'] as num?)?.toDouble() ?? 0,
        said: j['said'] as String?,
      );
    } catch (_) {
      return null;
    }
  }

  Future<void> savePosition(
    String exportId,
    int ms,
    DateTime now, {
    String? sentenceId,
    double offsetS = 0,
    String? said,
  }) => _prefs.setString(
    'player.pos.$exportId',
    jsonEncode({
      'ms': ms,
      'at': now.millisecondsSinceEpoch,
      'sid': ?sentenceId,
      if (sentenceId != null) 'off': offsetS,
      if (said != sentenceId) 'said': ?said,
    }),
  );

  /// The id of the streamed (or saved in parts) copy of [docId]. A file of the
  /// book keeps its place there too, so every copy goes on from the last one.
  static String bookId(String docId) => 'stream-$docId';

  /// Where [d] goes on, on its timeline [map]: its own place, or the book's
  /// when another copy of it played after that and [d] has that part.
  SavedPosition? placeIn(Download d, TimelineMap? map) {
    final own = position(d.exportId), book = position(bookId(d.docId));
    final sid = book?.sentenceId;
    if (book == null ||
        sid == null ||
        own != null && !book.updatedAt.isAfter(own.updatedAt)) {
      return own;
    }
    final ms = map?.msForSentenceOrNext(sid, book.offsetS);
    return ms == null
        ? own
        : SavedPosition(
            ms,
            book.updatedAt,
            sentenceId: sid,
            offsetS: book.offsetS,
            said: book.said,
          );
  }

  Future<void> removePosition(String exportId) =>
      _prefs.remove('player.pos.$exportId');

  /// The audio of a streamed book was replaced by another voice, in which the
  /// seconds saved mean something else: its place becomes the start of the
  /// sentence.
  Future<void> toSentenceStart(String exportId) async {
    final p = position(exportId);
    final sid = p?.said ?? p?.sentenceId;
    if (p == null || sid == null || p.offsetS == 0) return;
    await savePosition(exportId, p.ms, p.updatedAt, sentenceId: sid);
  }

  /// What was last opened for playback: `stream` (id = doc id) or
  /// `download` (id = export id). Null before anything was played.
  ({String kind, String id})? lastPlayed() {
    final raw = _prefs.getString('player.last');
    if (raw == null) return null;
    try {
      final j = jsonDecode(raw) as Map<String, dynamic>;
      return (kind: j['kind'] as String, id: j['id'] as String);
    } catch (_) {
      return null;
    }
  }

  Future<void> saveLastPlayed(String kind, String id) =>
      _prefs.setString('player.last', jsonEncode({'kind': kind, 'id': id}));

  double speed(String exportId) =>
      _prefs.getDouble('player.speed.$exportId') ?? 1.0;
  Future<void> saveSpeed(String exportId, double v) =>
      _prefs.setDouble('player.speed.$exportId', v);

  Map<String, PendingPosition> _pending() {
    final raw = _prefs.getString('player.pending');
    if (raw == null) return {};
    try {
      final m = jsonDecode(raw) as Map<String, dynamic>;
      return {
        for (final e in m.entries)
          e.key: PendingPosition.fromJson(e.value as Map<String, dynamic>),
      };
    } catch (_) {
      return {};
    }
  }

  Future<void> _savePending(Map<String, PendingPosition> m) => _prefs.setString(
    'player.pending',
    jsonEncode({for (final e in m.entries) e.key: e.value.toJson()}),
  );

  List<PendingPosition> pending() => _pending().values.toList();

  /// Latest wins per doc.
  Future<void> savePending(PendingPosition p) {
    final m = _pending();
    // One picked earlier but only sent now (a clock set back aside). Not one
    // from before the app started: the clock can have been corrected since.
    final cur = m[p.docId];
    if (cur != null &&
        _savedNow.contains(p.docId) &&
        cur.atMs > p.atMs &&
        cur.atMs <= DateTime.now().millisecondsSinceEpoch + 90000) {
      return Future.value();
    }
    m[p.docId] = p;
    _savedNow.add(p.docId);
    return _savePending(m);
  }

  /// The books with a pending place saved since the app started.
  final _savedNow = <String>{};

  /// Drops every pending sync (the pairing they belonged to is gone).
  Future<void> clearAllPending() => _prefs.remove('player.pending');

  /// Clears [p] unless another one of its book replaced it meanwhile, which
  /// can have the same time (one pause) or an older one (a clock set back).
  Future<void> clearPending(PendingPosition p) {
    final m = _pending();
    final cur = m[p.docId];
    if (cur == null ||
        cur.atMs != p.atMs ||
        cur.sentenceId != p.sentenceId ||
        cur.offsetS != p.offsetS) {
      return Future.value();
    }
    m.remove(p.docId);
    return _savePending(m);
  }
}

/// Pushes positions to the desktop; keeps them pending while offline.
class PositionSyncer {
  PositionSyncer({
    required this.store,
    required this.api,
    this.onTransportError,
    this.onPushed,
    this.hold,
    this.onPhone,
    this.staleAfter = const Duration(seconds: 30),
    this.retryMin = const Duration(seconds: 2),
    this.retryMax = const Duration(seconds: 30),
    DateTime Function()? now,
  }) : _now = now ?? phoneNow;
  final DateTime Function() _now;

  /// Entries recorded longer ago than this (e.g. while offline, last night)
  /// are checked against the desktop's `last_active_at` before pushing, so an
  /// old position never overwrites a newer one. Fresh ones skip the check.
  final Duration staleAfter;
  final PlayerStore store;

  /// The connected api, or null when offline.
  final KotobaApi? Function() api;
  final void Function(Object error)? onTransportError;

  /// Connected to the desktop right now (the same check [flush] uses).
  bool get online => api() != null;

  /// Called after a position reached the desktop (the library refreshes).
  final void Function()? onPushed;

  /// Keeps the connection open in the background; returns its release. A
  /// place is often sent as the app is left, which closes it.
  final void Function() Function()? hold;

  /// Whether a book is in this phone's own Library.
  final bool Function(String docId)? onPhone;

  /// How soon a place that couldn't be sent is tried again while the desktop
  /// is connected (doubling). Without a connection the next one does it.
  final Duration retryMin;
  final Duration retryMax;
  Timer? _retry;
  Duration? _retryIn;

  /// The request that is running.
  CancelToken? _request;

  /// The last place sent per book, answered or not.
  final _sent = <String, PendingPosition>{};

  /// Whether the desktop's place is one from here: it can have arrived late
  /// and look newer than what was read here after it.
  bool _isOurs(DocSummary doc) {
    final s = _sent[doc.id];
    return s != null &&
        s.sentenceId == doc.positionSentenceId &&
        (s.offsetS - doc.positionOffsetS).abs() < 0.001;
  }

  Future<void> push(PendingPosition p) async {
    final release = online ? hold?.call() : null;
    try {
      await store.savePending(p);
      await flush();
    } finally {
      release?.call();
    }
  }

  /// Keeps [p] to be sent with the next [flush]: Android can end the app
  /// while it plays, before there was anything to [push].
  Future<void> remember(PendingPosition p) => store.savePending(p);

  /// Sends the pending positions, oldest first. Calls made while one runs
  /// fold into it. With [reconnected] the request it waits for is given up
  /// first: it went over the old connection and may never be answered.
  Future<void> flush({bool reconnected = false}) {
    if (reconnected) _request?.cancel();
    return _flush.run();
  }

  void dispose() => _retry?.cancel();

  late final _flush = CoalescingRunner(() async {
    _retry?.cancel();
    final done = await _flushPass();
    if (done || !online) {
      _retryIn = null;
    } else {
      final d = _retryIn ?? retryMin;
      _retryIn = Duration(
        milliseconds: math.min(d.inMilliseconds * 2, retryMax.inMilliseconds),
      );
      _retry = Timer(d, () => unawaited(flush()));
    }
    return done;
  });

  /// [work], or [TransferCancelled] as soon as [cancel] says so: a request
  /// that still waits for a socket doesn't end by itself then.
  static Future<T> _unless<T>(CancelToken cancel, Future<T> work) {
    final given = Completer<T>();
    final off = cancel.listen(() {
      if (!given.isCompleted) given.completeError(TransferCancelled());
    });
    return Future.any([work, given.future]).whenComplete(off);
  }

  /// False when it should stop (offline or the desktop refused us).
  Future<bool> _flushPass() async {
    for (final p in store.pending()) {
      final a = api();
      if (a == null) return false;
      final request = _request = CancelToken();
      try {
        final age = _now().millisecondsSinceEpoch - p.atMs;
        if (age > staleAfter.inMilliseconds) {
          final doc = await _unless(request, a.getDoc(p.docId));
          if (!_isOurs(doc) &&
              !shouldPushPending(
                localAtMs: p.atMs,
                desktopActiveAt: parseDesktopTime(doc.lastActiveAt),
              )) {
            // The desktop is newer: drop ours, the library refresh
            // (and the player's resume offer) adopts the desktop's.
            await store.clearPending(p);
            onPushed?.call();
            continue;
          }
        }
        _sent[p.docId] = p;
        await _unless(
          request,
          a.putPosition(
            p.docId,
            p.sentenceId,
            p.offsetS,
            // A year at most: a clock that was set can make it any number.
            age: () => Duration(
              milliseconds: (_now().millisecondsSinceEpoch - p.atMs).clamp(
                0,
                31536000000,
              ),
            ),
            atMs: p.atMs,
            cancel: request,
          ),
        );
        await store.clearPending(p);
        onPushed?.call();
      } on ApiException catch (e) {
        if (e.notFound && (onPhone?.call(p.docId) ?? false)) {
          // The desktop can take the book out of its Trash again: then the
          // place goes there too, like its bookmarks.
          continue;
        }
        // Doc gone (404) or rejected (400): retrying will not help.
        if (e.notFound || e.status == 400 || e.status == 422) {
          await store.clearPending(p);
        } else {
          // 401 (this phone was removed on the desktop) or a server
          // error: stop retrying but keep the entry pending; it is
          // cleared when the pairing is reset.
          if (e.unauthorized) onTransportError?.call(e);
          return false;
        }
      } on TransferCancelled {
        return true; // [flush] goes round again, on the new connection
      } catch (e) {
        onTransportError?.call(e);
        return false;
      }
    }
    return true;
  }
}
