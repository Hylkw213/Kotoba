// Reading/listening history helpers for the library. Pure Dart.
import '../player/logic/sync_decision.dart' show parseDesktopTime;
import '../protocol/models.dart';

/// "just now", "5 min ago", "3 hours ago", "yesterday", "2 days ago",
/// "3 months ago", "2 years ago".
String formatRelativeTime(DateTime then, DateTime now) {
  final d = now.difference(then);
  if (d.inMinutes < 1) return 'just now';
  if (d.inMinutes < 60) return '${d.inMinutes} min ago';
  if (d.inHours < 24) {
    return d.inHours == 1 ? '1 hour ago' : '${d.inHours} hours ago';
  }
  // Days of the calendar: 47 hours ago is not yesterday. In UTC, where each
  // has 24 hours.
  DateTime day(DateTime t) {
    final l = t.toLocal();
    return DateTime.utc(l.year, l.month, l.day);
  }

  final days = day(now).difference(day(then)).inDays;
  if (days <= 1) return 'yesterday';
  if (days < 30) return '$days days ago';
  if (days < 365) {
    final m = (days / 30).floor();
    return m == 1 ? '1 month ago' : '$m months ago';
  }
  final y = (days / 365).floor();
  return y == 1 ? '1 year ago' : '$y years ago';
}

/// The one "finished" rule: marked finished, or read to the very end
/// (>= 99.5%, which would otherwise show as "100% read").
bool isFinished(DocSummary d) =>
    d.finished || (d.readingProgress ?? 0) >= 0.995;

/// Whether the desktop has any reading position for [d].
bool hasDesktopHistory(DocSummary d) =>
    isFinished(d) ||
    (d.readingProgress ?? 0) > 0 ||
    d.positionSentenceId != null;

/// "8% read", "<1% read", "Finished", "In progress" or "Not started".
String progressText(DocSummary d) {
  if (isFinished(d)) return 'Finished';
  final p = d.readingProgress;
  if (p == null || p <= 0) {
    return d.positionSentenceId != null || d.startedOnPhone
        ? 'In progress'
        : 'Not started';
  }
  final pct = (p.clamp(0.0, 1.0) * 100).round();
  return pct == 0 ? '<1% read' : '$pct% read';
}

/// Library card meta line: "8% read", "Finished", "In progress" or "Not
/// started" (as the Continue row says it; no time). Under 1% shows nothing.
String shortProgress(DocSummary d) {
  if (isFinished(d)) return 'Finished';
  final p = d.readingProgress;
  if (p == null || p <= 0) {
    return d.positionSentenceId != null || d.startedOnPhone
        ? 'In progress'
        : 'Not started';
  }
  final pct = (p.clamp(0.0, 1.0) * 100).round();
  return pct == 0 ? '' : '$pct% read';
}

/// "8% read · 2 days ago" (the time only when the api sent `last_active_at`).
String historyLine(DocSummary d, DateTime now) {
  final t = parseDesktopTime(d.lastActiveAt);
  final base = progressText(d);
  if (t == null || !hasDesktopHistory(d)) return base;
  return '$base · ${formatRelativeTime(t, now)}';
}

/// The most recently active books, newest first: desktop `last_active_at` or
/// the phone's last listening time ([phoneTimes], by doc id), whichever is
/// newer. Books with history but no timestamp (the api does not return
/// `last_active_at` today) follow the timed ones in the api's order. Only
/// ready books; finished ones without phone activity are left out.
List<DocSummary> continueDocs(
  List<DocSummary> docs, {
  Map<String, DateTime> phoneTimes = const {},
  int limit = 3,
}) {
  final timed = <(DocSummary, DateTime)>[];
  final untimed = <DocSummary>[];
  for (final d in docs) {
    if (!d.isReady) continue;
    final desk = parseDesktopTime(d.lastActiveAt);
    final phone = phoneTimes[d.id];
    final t = desk == null
        ? phone
        : (phone != null && phone.isAfter(desk) ? phone : desk);
    if (isFinished(d) && phone == null) continue;
    if (t != null) {
      timed.add((d, t));
    } else if ((d.readingProgress ?? 0) > 0) {
      untimed.add(d);
    }
  }
  timed.sort((a, b) => b.$2.compareTo(a.$2));
  return [for (final e in timed) e.$1, ...untimed].take(limit).toList();
}
