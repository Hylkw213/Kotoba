// Search and sort for the library list. Pure Dart.
import '../player/logic/sync_decision.dart' show parseDesktopTime;
import '../protocol/models.dart';
import 'history.dart';

enum LibrarySort {
  recent('Recent'),
  title('Title'),
  progress('Progress');

  const LibrarySort(this.label);
  final String label;
}

/// Books whose title or file name contains every word of [query].
List<DocSummary> filterDocs(List<DocSummary> docs, String query) {
  final words = query
      .toLowerCase()
      .split(RegExp(r'\s+'))
      .where((w) => w.isNotEmpty)
      .toList();
  if (words.isEmpty) return docs;
  return [
    for (final d in docs)
      if (words.every(
        (w) =>
            d.title.toLowerCase().contains(w) ||
            d.filename.toLowerCase().contains(w),
      ))
        d,
  ];
}

/// Orders [docs] (given in the api's newest-added-first order); books that
/// are still being prepared always come last.
///
/// - recent: last activity (desktop or phone) first, then the rest as given
/// - title: A-Z, ignoring case
/// - progress: books in progress (most read first), then not started, then
///   finished ones
List<DocSummary> sortDocs(
  List<DocSummary> docs,
  LibrarySort sort, {
  Map<String, DateTime> phoneTimes = const {},
}) {
  final ready = [
    for (final d in docs)
      if (d.isReady) d,
  ];
  final rest = [
    for (final d in docs)
      if (!d.isReady) d,
  ];
  switch (sort) {
    case LibrarySort.recent:
      DateTime? when(DocSummary d) {
        final a = parseDesktopTime(d.lastActiveAt);
        final b = phoneTimes[d.id];
        if (a == null) return b;
        return b != null && b.isAfter(a) ? b : a;
      }

      final timed = [
        for (final d in ready)
          if (when(d) != null) d,
      ]..sort((a, b) => when(b)!.compareTo(when(a)!));
      final untimed = [
        for (final d in ready)
          if (when(d) == null) d,
      ];
      return [...timed, ...untimed, ...rest];
    case LibrarySort.title:
      int byTitle(DocSummary a, DocSummary b) =>
          a.title.toLowerCase().compareTo(b.title.toLowerCase());
      return [...ready..sort(byTitle), ...rest..sort(byTitle)];
    case LibrarySort.progress:
      int rank(DocSummary d) =>
          isFinished(d) ? 2 : ((d.readingProgress ?? 0) > 0 ? 0 : 1);
      final l = [...ready];
      // List.sort is not stable: break ties by the original position.
      final pos = {for (var i = 0; i < l.length; i++) l[i].id: i};
      l.sort((a, b) {
        final r = rank(a).compareTo(rank(b));
        if (r != 0) return r;
        if (rank(a) == 0) {
          final c = (b.readingProgress ?? 0).compareTo(a.readingProgress ?? 0);
          if (c != 0) return c;
        }
        return pos[a.id]!.compareTo(pos[b.id]!);
      });
      return [...l, ...rest];
  }
}
