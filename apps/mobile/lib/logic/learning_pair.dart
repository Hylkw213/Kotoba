/// The two books of a pair to learn with (#325): which one is learned from,
/// which one stands beside it, and whether they belong together at all. The
/// same rules as the desktop's `lib/learningPair.ts`. Pure Dart.
library;

import '../protocol/learning.dart' show ReferenceState, ReferenceStatus;
import '../protocol/models.dart';
import 'prepare_estimate.dart';

/// The languages the user reads, best first: the computer's setting, else
/// the phone's language and English.
List<String> languagesRead(List<String>? setting, String phoneLanguage) {
  if (setting != null && setting.isNotEmpty) return setting;
  final own = primaryLanguage(phoneLanguage) ?? 'en';
  return own == 'en' ? const ['en'] : [own, 'en'];
}

/// How well the user reads a book's language: 0 is best, [reads]' length
/// not at all.
int _rank(DocSummary d, List<String> reads) {
  final i = reads.indexOf(primaryLanguage(d.language) ?? '');
  return i < 0 ? reads.length : i;
}

/// Whether a book is rather the translation: in a language the user reads.
bool isRead(DocSummary d, List<String> reads) => _rank(d, reads) < reads.length;

/// Whether [ours] and [theirs], which came together, are the wrong way
/// round: the translation is the one in the language the user reads best.
/// [theirs] is null for one book on its own.
bool isTurned(DocSummary ours, DocSummary? theirs, List<String> reads) =>
    theirs == null
    ? isRead(ours, reads)
    : _rank(ours, reads) < _rank(theirs, reads);

/// Why these two can't be a pair, or null.
String? pairProblem(DocSummary ours, DocSummary theirs) {
  if (ours.id == theirs.id) {
    return 'This is the same file twice. Add the book in another language too.';
  }
  final l = primaryLanguage(ours.language);
  if (l != null && l == primaryLanguage(theirs.language)) {
    return 'Both are in ${languageName(l)}. One has to be in the language you '
        'are learning. If a language is wrong, change it above.';
  }
  return null;
}

/// Whether a finished match says these are not the same book: two editions
/// of one book match for 80% or more, two different books for less than 30%;
/// a shortened edition is in between.
bool looksWrong(ReferenceState r) =>
    !r.machine && r.status == ReferenceStatus.ready && (r.covered ?? 1) < 0.45;

/// Books to learn with: in a language a voice on the computer speaks
/// ([speakable]; null when unknown), or not known yet; the ones the user
/// doesn't read already first.
List<DocSummary> booksToLearn(
  List<DocSummary> docs,
  List<String> reads,
  Set<String>? speakable,
) =>
    [
      for (final d in docs)
        if (d.isReady && !d.learning)
          if (primaryLanguage(d.language) case final l
              when l == null || speakable == null || speakable.contains(l))
            d,
    ]..sort((a, b) {
      final read = (isRead(a, reads) ? 1 : 0) - (isRead(b, reads) ? 1 : 0);
      return read != 0 ? read : _byTitle(a, b);
    });

bool _sameAuthor(DocSummary a, DocSummary b) =>
    (a.author ?? '').isNotEmpty && a.author == b.author;

/// Books that can stand beside [book]: in another language, the ones in a
/// language the user reads first, then the same author's.
List<DocSummary> editionCandidates(
  DocSummary book,
  List<DocSummary> docs,
  List<String> reads,
) =>
    [
      for (final d in docs)
        if (d.id != book.id &&
            d.isReady &&
            primaryLanguage(d.language) != null &&
            !sameLanguage(d.language, book.language))
          d,
    ]..sort((a, b) {
      final rank = _rank(a, reads) - _rank(b, reads);
      if (rank != 0) return rank;
      final author =
          (_sameAuthor(a, book) ? 0 : 1) - (_sameAuthor(b, book) ? 0 : 1);
      return author != 0 ? author : _byTitle(a, b);
    });

/// By the same author, in a language the user reads: maybe this very book.
List<DocSummary> editionGuesses(
  DocSummary book,
  List<DocSummary> docs,
  List<String> reads,
) => [
  for (final d in editionCandidates(book, docs, reads))
    if (_sameAuthor(d, book) && isRead(d, reads)) d,
].take(2).toList();

int _byTitle(DocSummary a, DocSummary b) =>
    a.title.toLowerCase().compareTo(b.title.toLowerCase());

/// "485 MB", "3.0 GB": the same as the computer says it.
String sizeText(double mb) => mb >= 1000
    ? '${(mb / 1000).toStringAsFixed(1)} GB'
    : '${mb < 1 ? 1 : mb.round()} MB';
