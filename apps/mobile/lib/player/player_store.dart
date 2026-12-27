import 'dart:async';
import 'dart:convert';

import 'package:shared_preferences/shared_preferences.dart';

import '../logic/coalescing_runner.dart';
import '../protocol/kotoba_api.dart';
import '../protocol/models.dart';
import 'logic/sync_decision.dart';
import 'logic/timeline_map.dart';

class SavedPosition {
  const SavedPosition(
    this.ms,
    this.updatedAt, {
    this.sentenceId,
    this.offsetS = 0,
  });
  final int ms;
  final DateTime updatedAt;

  /// Where in the text [ms] was (a streamed book): its timeline is built
  /// from estimates until the real durations arrive, so the same number of
  /// milliseconds points elsewhere later. Null for files (fixed timeline).
  final String? sentenceId;

  /// Seconds into [sentenceId]'s chunk, as the desktop stores positions.
  final double offsetS;

  /// [ms] mapped onto [map] through [sentenceId] when known (what follows it
  /// when that part is skipped now); [ms] otherwise.
  int msOn(TimelineMap? map) {
    final sid = sentenceId;
    if (sid == null || map == null) return ms;
    return map.msForSentenceOrNext(sid, offsetS) ?? ms;
  }
}

/// Local persistence: position + speed per exportId, pending desktop syncs.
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
  }) => _prefs.setString(
    'player.pos.$exportId',
    jsonEncode({
      'ms': ms,
      'at': now.millisecondsSinceEpoch,
      'sid': ?sentenceId,
      if (sentenceId != null) 'off': offsetS,
    }),
  );

  Future<void> removePosition(String exportId) =>
      _prefs.remove('player.pos.$exportId');

  /// The audio of a streamed book was replaced by another voice, in which the
  /// seconds saved mean something else: its place becomes the start of the
  /// sentence.
  Future<void> toSentenceStart(String exportId) async {
    final p = position(exportId);
    final sid = p?.sentenceId;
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
    m[p.docId] = p;
    return _savePending(m);
  }

  /// Drops every pending sync (the pairing they belonged to is gone).
  Future<void> clearAllPending() => _prefs.remove('player.pending');

  /// Clears the doc's entry unless a newer one replaced it meanwhile.
  Future<void> clearPending(String docId, int atMs) {
    final m = _pending();
    final cur = m[docId];
    if (cur == null || cur.atMs > atMs) return Future.value();
    m.remove(docId);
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
    this.staleAfter = const Duration(seconds: 30),
    DateTime Function()? now,
  }) : _now = now ?? DateTime.now;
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

  Future<void> push(PendingPosition p) async {
    await store.savePending(p);
    await flush();
  }

  /// Sends the pending positions, oldest first. Calls made while one runs
  /// fold into it.
  Future<void> flush() => _flush.run();

  late final _flush = CoalescingRunner(_flushPass);

  /// False when it should stop (offline or the desktop refused us).
  Future<bool> _flushPass() async {
    for (final p in store.pending()) {
      final a = api();
      if (a == null) return false;
      try {
        final age = _now().millisecondsSinceEpoch - p.atMs;
        if (age > staleAfter.inMilliseconds) {
          final doc = await a.getDoc(p.docId);
          if (!shouldPushPending(
            localAtMs: p.atMs,
            desktopActiveAt: parseDesktopTime(doc.lastActiveAt),
          )) {
            // The desktop is newer: drop ours, the library refresh
            // (and the player's resume offer) adopts the desktop's.
            await store.clearPending(p.docId, p.atMs);
            onPushed?.call();
            continue;
          }
        }
        await a.putPosition(p.docId, p.sentenceId, p.offsetS);
        await store.clearPending(p.docId, p.atMs);
        onPushed?.call();
      } on ApiException catch (e) {
        // Doc gone (404) or rejected (400): retrying will not help.
        if (e.notFound || e.status == 400 || e.status == 422) {
          await store.clearPending(p.docId, p.atMs);
        } else {
          // 401 (this phone was removed on the desktop) or a server
          // error: stop retrying but keep the entry pending; it is
          // cleared when the pairing is reset.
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
}
