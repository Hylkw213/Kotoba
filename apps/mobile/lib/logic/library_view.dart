// Search and sort for the library list. Pure Dart.
import '../player/logic/sync_decision.dart' show parseDesktopTime;
import '../protocol/models.dart';
import 'download_text.dart' show wholePercent;
import 'history.dart';
import 'name_order.dart';
import 'search_fold.dart';

enum LibrarySort {
  recent('Recent'),
  title('Title'),
  progress('Progress'),
  author('Author'),
  series('Series');

  const LibrarySort(this.label);
  final String label;
}

/// The library's shelf filter: `null` = all books, a smart shelf key, or
/// `c:<collection id>`. Smart shelves are derived, not stored (same rules as
/// the desktop).
const shelfInProgress = 'in-progress';
const shelfFinished = 'finished';
const shelfNotStarted = 'not-started';

/// The computer has the whole book's audio, asked for with Prepare (the
/// desktop's "Prepared" shelf).
const shelfPrepared = 'prepared';

/// The books to learn a language with: there by itself while there are any.
const shelfLearning = 'learning';

/// Books that play without the computer (downloaded, or partly saved).
/// Not a desktop shelf: it depends on this phone, so it takes the set of
/// such books ([filterShelf]'s `onPhone`).
const shelfOnPhone = 'on-phone';

const smartShelves = <(String, String)>[
  (shelfInProgress, 'In progress'),
  (shelfFinished, 'Finished'),
  (shelfNotStarted, 'Not started'),
  (shelfPrepared, 'Prepared'),
  (shelfLearning, 'Languages'),
];

/// Whether the computer has prepared all of [d]: it was asked for the whole
/// book (`audio_mode` full), it has left the queue ([queued] holds the ids
/// still in it) and the computer says when it finished (`prepared_at`, which
/// it clears again when the audio is removed).
bool isPrepared(DocSummary d, {Set<String> queued = const {}}) =>
    d.isReady &&
    d.audioMode == 'full' &&
    d.preparedAt != null &&
    !queued.contains(d.id);

String collectionShelf(String id) => 'c:$id';

/// What the computer is doing with a book in its preparation queue, for the
/// card's meta line (the desktop card's words): "Couldn't finish",
/// "Preparing 40%", "Paused" (the queue is held, and this isn't the book the
/// computer goes on reading to a listener), "Waiting for the voice" (it isn't
/// running) or "Up next · #2". Null for a book not in the queue.
String? queueStatus(DesktopQueueItem? q, {bool paused = false}) {
  if (q == null) return null;
  if (q.isFailed) return "Couldn't finish";
  if (q.isGenerating) return 'Preparing ${wholePercent(q.fraction)}%';
  if (paused) return 'Paused';
  return q.waitsForVoice
      ? 'Waiting for the voice'
      : 'Up next · #${q.position + 1}';
}

/// Whether [d] is on the smart shelf [shelf] (for a collection's, see
/// [filterShelf]).
bool inShelf(
  DocSummary d,
  String? shelf, {
  Set<String> onPhone = const {},
  Set<String> queued = const {},
}) {
  if (shelf == null) return true;
  if (shelf == shelfOnPhone) return onPhone.contains(d.id);
  if (shelf == shelfLearning) return d.learning;
  if (shelf == shelfPrepared) return isPrepared(d, queued: queued);
  final started =
      (d.readingProgress ?? 0) > 0 ||
      (d.readingProgress == null && d.positionSentenceId != null) ||
      d.startedOnPhone;
  switch (shelf) {
    case shelfInProgress:
      return started && !isFinished(d);
    case shelfFinished:
      return isFinished(d);
    case shelfNotStarted:
      return !started && !isFinished(d);
    default:
      return false;
  }
}

List<DocSummary> filterShelf(
  List<DocSummary> docs,
  String? shelf, {
  Set<String> onPhone = const {},
  Set<String> queued = const {},
  List<PhoneCollection> collections = const [],
}) {
  if (shelf == null) return docs;
  for (final c in collections) {
    if (collectionShelf(c.id) != shelf) continue;
    return [
      for (final d in docs)
        if (c.bookIds.contains(d.id)) d,
    ];
  }
  return [
    for (final d in docs)
      if (inShelf(d, shelf, onPhone: onPhone, queued: queued)) d,
  ];
}

/// Books whose title, file name, author or series contains every word of
/// [query], ignoring case and accents: "cafe" finds "Café" (#276).
List<DocSummary> filterDocs(List<DocSummary> docs, String query) {
  final words = foldForSearch(
    query,
  ).split(RegExp(r'\s+')).where((w) => w.isNotEmpty).toList();
  if (words.isEmpty) return docs;
  return [
    for (final d in docs)
      if (_matchesAll(
        foldForSearch(
          [d.title, d.filename, d.author ?? '', d.series ?? ''].join('\n'),
        ),
        words,
      ))
        d,
  ];
}

bool _matchesAll(String folded, List<String> words) =>
    words.every(folded.contains);

/// Orders [docs] (given in the api's newest-added-first order); books that
/// are still being prepared always come last.
///
/// - recent: last activity (desktop or phone) first, then the rest as given
/// - title: A-Z ([nameOrder])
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
      final names = nameOrder();
      int byTitle(DocSummary a, DocSummary b) => names(a.title, b.title);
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
    case LibrarySort.author:
    case LibrarySort.series:
      // The grouped sorts: flattened order here, headers via [groupDocs].
      return [for (final s in groupDocs(docs, sort)) ...s.docs];
  }
}

/// "Book 2 of Saga" (null without a series; just the series when the
/// book has no number).
String? seriesLabel(DocSummary d) {
  final s = d.series;
  if (s == null || s.isEmpty) return null;
  final i = d.seriesIndex;
  if (i == null) return s;
  final n = i == i.roundToDouble() ? i.toInt().toString() : i.toString();
  return 'Book $n of $s';
}

const unknownAuthor = 'Unknown author';
const noSeries = 'Not in a series';

class DocGroup {
  const DocGroup(this.heading, this.docs);
  final String heading;
  final List<DocSummary> docs;
}

int _bySeriesOrder(DocSummary a, DocSummary b, Comparator<String> names) {
  final ai = a.seriesIndex ?? double.infinity;
  final bi = b.seriesIndex ?? double.infinity;
  if (ai != bi) return ai < bi ? -1 : 1;
  return names(a.title, b.title);
}

int _byAuthorOrder(DocSummary a, DocSummary b, Comparator<String> names) {
  final sa = a.series != null && a.series!.isNotEmpty;
  final sb = b.series != null && b.series!.isNotEmpty;
  if (sa != sb) return sa ? -1 : 1;
  if (sa) {
    final c = names(a.series!, b.series!);
    if (c != 0) return c;
    return _bySeriesOrder(a, b, names);
  }
  return names(a.title, b.title);
}

/// Sections for the author / series sorts: by author (then series, then
/// number) or by series (then number). Books with no author / series go in a
/// last section. A book still being prepared stays in its own section, after
/// the books there that are ready, as it comes last in the other sorts
/// ([sortDocs]) (#277).
List<DocGroup> groupDocs(List<DocSummary> docs, LibrarySort sort) {
  final byAuthor = sort == LibrarySort.author;
  String? keyOf(DocSummary d) {
    final v = byAuthor ? d.author : d.series;
    return (v == null || v.trim().isEmpty) ? null : v.trim();
  }

  final groups = <String, List<DocSummary>>{};
  final unknown = <DocSummary>[];
  for (final d in docs) {
    final k = keyOf(d);
    if (k == null) {
      unknown.add(d);
    } else {
      (groups[k] ??= []).add(d);
    }
  }
  Comparator<DocSummary> readyFirst(Comparator<DocSummary> order) =>
      (a, b) => a.isReady != b.isReady ? (a.isReady ? -1 : 1) : order(a, b);
  final names = nameOrder();
  final order = readyFirst(
    (a, b) =>
        byAuthor ? _byAuthorOrder(a, b, names) : _bySeriesOrder(a, b, names),
  );
  final keys = groups.keys.toList()..sort(names);
  return [
    for (final k in keys) DocGroup(k, groups[k]!..sort(order)),
    if (unknown.isNotEmpty)
      DocGroup(
        byAuthor ? unknownAuthor : noSeries,
        unknown..sort(
          readyFirst(
            (a, b) => byAuthor
                ? _byAuthorOrder(a, b, names)
                : names(a.title, b.title),
          ),
        ),
      ),
  ];
}

/// The Library's first filter, a drop-down (#344): how much of a book's
/// audio from the computer is on this phone. Full audio is (nearly, 95%)
/// all of it, in the computer's voice; Partial audio leaves some or all of
/// the book to the phone voice. The shelves filter within it.
enum AudioFilter {
  full('Full audio', "In your computer's voice"),
  partial('Partial audio', 'The phone voice reads some or all of it'),
  all('All books', 'Everything on this phone');

  const AudioFilter(this.label, this.description);
  final String label;
  final String description;

  /// Whether a book with ([full]) or without all its audio passes.
  bool admits({required bool full}) => switch (this) {
    AudioFilter.full => full,
    AudioFilter.partial => !full,
    AudioFilter.all => true,
  };
}
