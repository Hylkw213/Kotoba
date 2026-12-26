// Listening sessions for the stats (listening-features-plan item 9). Pure
// Dart: the same rules as the desktop's web/src/player/listeningSessions.ts.
//
// [ListeningSessionTracker] is fed one [SessionSample] of player state on
// every change (and every few seconds) and reports a growing [PhoneSession]
// through `onSession`; the desktop upserts by id, so re-reporting the same
// session never double counts.
//
// A session ends after the player has been paused for more than
// [sessionGap], on a book switch, when the book finishes, on [endNow] (app
// closed, pairing reset) -- the sleep timer pauses through the ordinary
// pause path. It is re-reported every [sessionFlush] while playing and when
// playback pauses. Anything under [minSessionSeconds] is never reported.
import '../../state/local_books.dart';
import '../../protocol/listening_session.dart';

const sessionGap = Duration(minutes: 2);
const sessionFlush = Duration(minutes: 1);
const minSessionSeconds = 5;

/// One sample can add at most this much listening, so a suspended phone or
/// a stalled timer cannot turn into hours of "listening".
const maxTick = Duration(seconds: 30);

class SessionSample {
  const SessionSample({
    required this.docId,
    required this.playing,
    required this.ended,
    this.sentenceId,
    this.speed = 1.0,
  });
  final String? docId;

  /// Sound is actually being produced.
  final bool playing;

  /// Playback ran off the end of the book.
  final bool ended;
  final String? sentenceId;
  final double speed;
}

class _Live {
  _Live(this.id, this.docId, this.startedAt)
    : lastActive = startedAt,
      lastSent = startedAt;
  final String id;
  final String docId;
  final DateTime startedAt;
  DateTime lastActive;
  DateTime? lastTick;
  DateTime? pausedAt;
  double listenedS = 0;
  double contentS = 0;
  String? startSentence;
  String? endSentence;
  bool reachedEnd = false;
  DateTime lastSent;
  bool dirty = false;
}

class ListeningSessionTracker {
  ListeningSessionTracker({
    required this.newId,
    required this.deviceId,
    required this.onSession,
  });

  final String Function() newId;

  /// The pairing's device id, or null when not paired (nothing is recorded).
  final String? Function() deviceId;
  final void Function(PhoneSession session) onSession;

  _Live? _cur;

  void update(SessionSample s, DateTime now) {
    if (_cur != null && s.docId != _cur!.docId) _end(now); // book switch
    final docId = s.docId;

    if (s.playing && docId != null) {
      final live = _cur ??= _Live(newId(), docId, now);
      live.pausedAt = null;
      final tick = live.lastTick;
      if (tick != null) {
        final ms = now
            .difference(tick)
            .inMilliseconds
            .clamp(0, maxTick.inMilliseconds);
        live.listenedS += ms / 1000;
        live.contentS += ms / 1000 * (s.speed >= 0 ? s.speed : 1.0);
      }
      live.lastTick = now;
      live.lastActive = now;
      final sentence = s.sentenceId;
      if (sentence != null) {
        live.startSentence ??= sentence;
        live.endSentence = sentence;
      }
      live.dirty = true;
      if (now.difference(live.lastSent) >= sessionFlush) _flush(live, now);
      return;
    }

    final cur = _cur;
    if (cur == null) return;
    if (cur.lastTick != null) {
      // Just stopped playing: remember when, and report what we have.
      cur.lastTick = null;
      cur.pausedAt = now;
      _flush(cur, now);
    }
    if (s.ended && s.docId == cur.docId) {
      cur.reachedEnd = true;
      cur.dirty = true;
      _end(now);
    } else if (cur.pausedAt != null &&
        now.difference(cur.pausedAt!) > sessionGap) {
      _end(now);
    }
  }

  /// Ends the running session now (app closed, pairing reset).
  void endNow(DateTime now) => _end(now);

  /// Reports the running session without ending it (the app is going to the
  /// background, where it may be killed).
  void flushNow(DateTime now) {
    final cur = _cur;
    if (cur != null && cur.dirty) _flush(cur, now);
  }

  void _end(DateTime now) {
    final cur = _cur;
    if (cur == null) return;
    _cur = null;
    if (cur.dirty) _flush(cur, now);
  }

  void _flush(_Live cur, DateTime now) {
    if (cur.listenedS < minSessionSeconds) return;
    // The phone's own books count without a paired computer too.
    final device =
        deviceId() ?? (LocalBooks.owns(cur.docId) ? 'unpaired' : null);
    if (device == null) return;
    cur.lastSent = now;
    cur.dirty = false;
    onSession(
      PhoneSession(
        id: cur.id,
        docId: cur.docId,
        device: 'phone:$device',
        startedAt: cur.startedAt.toUtc().toIso8601String(),
        endedAt: cur.lastActive.toUtc().toIso8601String(),
        listenedS: _round1(cur.listenedS),
        contentS: _round1(cur.contentS),
        startSentenceId: cur.startSentence,
        endSentenceId: cur.endSentence,
        reachedEnd: cur.reachedEnd,
      ),
    );
  }
}

double _round1(double v) => (v * 10).round() / 10;

/// Listening time on this phone for the settings summary card.
class ListeningSummary {
  const ListeningSummary({required this.todayS, required this.weekS});
  final double todayS;

  /// The last 7 days, today included.
  final double weekS;
  bool get isEmpty => weekS <= 0;
}

/// [sessions] bucketed by the local day they started on.
ListeningSummary summarize(Iterable<PhoneSession> sessions, DateTime now) {
  final today = DateTime(now.year, now.month, now.day);
  final weekStart = DateTime(now.year, now.month, now.day - 6);
  var todayS = 0.0, weekS = 0.0;
  for (final s in sessions) {
    final l = s.started.toLocal();
    final day = DateTime(l.year, l.month, l.day);
    if (day.isBefore(weekStart) || day.isAfter(today)) continue;
    weekS += s.listenedS;
    if (day == today) todayS += s.listenedS;
  }
  return ListeningSummary(todayS: todayS, weekS: weekS);
}

/// "0 min", "<1 min", "42 min", "1 h", "2 h 05 min".
String formatListening(double seconds) {
  if (!(seconds > 0)) return '0 min';
  if (seconds < 60) return '<1 min';
  final total = (seconds / 60).round();
  if (total < 60) return '$total min';
  final h = total ~/ 60, m = total % 60;
  return m == 0 ? '$h h' : '$h h ${m.toString().padLeft(2, '0')} min';
}

/// Keeps what the summary card and unsynced sessions need: everything
/// pending, and synced sessions from the last [keepDays] days.
List<PhoneSession> pruneSessions(
  List<PhoneSession> all,
  DateTime now, {
  int keepDays = 14,
}) {
  final cutoff = now.subtract(Duration(days: keepDays));
  return [
    for (final s in all)
      if (s.dirty || s.started.isAfter(cutoff)) s,
  ];
}
