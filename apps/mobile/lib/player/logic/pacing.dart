/// How fast a book is read to someone learning its language (#325), from
/// word by word to faster than normal, and where to stop inside a sentence.
/// The same paces and stops as on the desktop
/// (`apps/web/src/player/pacing.ts`). Pure: `LearnerListening` does the
/// stopping.
library;

import 'dart:math' as math;

import '../../protocol/code_points.dart';
import '../../protocol/text_models.dart';

/// Where to stop inside a sentence, and how long it is silent at a stop, as
/// it is heard: the same at every one, or it sounds as if something hangs.
enum Stops {
  words(0.5),
  groups(0.4);

  const Stops(this.silenceS);
  final double silenceS;
}

enum Pace {
  word(
    'Words',
    'Stops after every word, then says the whole sentence. For your first '
        'steps.',
    stops: Stops.words,
    rate: 0.8,
    after: 1.5,
  ),
  slow(
    'Slow',
    'A little slower, with a short stop after every few words. Around A1–A2.',
    speed: 0.8,
    stops: Stops.groups,
    after: 1,
  ),
  relaxed(
    'Relaxed',
    'A little slower, with a breath after every sentence. Around A2–B1.',
    speed: 0.9,
    after: 0.7,
  ),
  normal('Normal', 'As the voice reads it. Around B1–B2.'),
  fast('Fast', 'Faster than normal, to train your ear. From B2.', speed: 1.25);

  const Pace(
    this.label,
    this.hint, {
    this.speed = 1,
    this.stops,
    this.rate = 1,
    this.after,
  });
  final String label, hint;

  /// Times the speed the user chose for the book.
  final double speed;
  final Stops? stops;

  /// How much slower than that the words are said between stops.
  final double rate;

  /// Seconds after a sentence, when the user didn't set a pause.
  final double? after;
}

/// The turtle button: one sentence again, first slowly, then word by word,
/// then slowly again...
enum Turtle {
  slow(Stops.groups, 0.7),
  words(Stops.words, 0.75);

  const Turtle(this.stops, this.speed);
  final Stops stops;
  final double speed;
}

/// The speed instead of stops when nobody knows when each word is said.
const noStopsSpeed = 0.6;

// Never on their own: they belong to the word before them.
final _leansBack = {
  'ja':
      'は が を に で と も の へ や か ね よ な ん から まで より だけ など って では には とは でも だ です でし '
              'でした ます まし ました ません た て い いる'
          .split(' ')
          .toSet(),
  'zh': '的 了 着 过 吗 呢 吧 啊 们 地 得 之 也 者 矣 乎 焉'.split(' ').toSet(),
};
final _hasWord = RegExp(r'[\p{L}\p{N}]', unicode: true);
final _notWord = RegExp(r'[^\p{L}\p{N}]', unicode: true);
final _clauseEnd = RegExp(
  r'[,;:.!?…،،、，；：。！？—–][^\p{L}\p{N}]*$',
  unicode: true,
);

/// Shorter than this and a word on its own is only a click ("y", "a").
const _shortestS = 0.14;
const _mostWords = 4;
const _longestS = 1.7;

class _Unit {
  _Unit(this.text, this.s, this.e, this.charEnd, this.stop, this.quiet);
  String text;
  double s, e;
  int charEnd;

  /// Where the computer says to stop after it, and how long the voice is
  /// silent there.
  double? stop, quiet;

  void add(_Unit w, {String between = ''}) {
    text += between + w.text;
    e = math.max(e, w.e);
    charEnd = w.charEnd;
    stop = w.stop;
    quiet = w.quiet;
  }
}

/// The words with what is written up to the next one (a comma, mostly), and
/// joined where the reader has one word: a voice can time すかせた in two.
List<_Unit> _whole(
  List<ChunkWord> words,
  String text,
  CodePoints cp,
  Set<int>? ends,
) {
  final out = <_Unit>[];
  for (final (i, w) in words.indexed) {
    final to = i + 1 < words.length ? words[i + 1].charStart : w.charEnd;
    // After the last one: its own punctuation at most.
    final written = text
        .substring(cp.unit(w.charStart), cp.unit(math.max(to, w.charEnd)))
        .trim();
    final unit = _Unit(written, w.startS, w.endS, w.charEnd, w.stop, w.quiet);
    final last = out.lastOrNull;
    if (last != null &&
        ends != null &&
        !ends.contains(last.charEnd) &&
        last.charEnd == w.charStart) {
      last.add(unit);
    } else {
      out.add(unit);
    }
  }
  return out;
}

List<_Unit> _units(List<_Unit> words, String language) {
  final out = <_Unit>[];
  _Unit? carry;
  for (final w in words) {
    if (out.isNotEmpty &&
        carry == null &&
        (!_hasWord.hasMatch(w.text) ||
            (_leansBack[language]?.contains(w.text.replaceAll(_notWord, '')) ??
                false))) {
      out.last.add(w);
      continue;
    }
    final unit = carry == null ? w : (carry..add(w, between: ' '));
    if (!_hasWord.hasMatch(unit.text) ||
        (unit.e - unit.s < _shortestS && !_clauseEnd.hasMatch(unit.text))) {
      carry = unit;
    } else {
      out.add(unit);
      carry = null;
    }
  }
  if (carry != null) out.add(carry);
  return out;
}

/// Between two words: where the computer heard the quietest spot, else in
/// the middle of the silence, or right before the next.
double _between(_Unit a, _Unit b) {
  if (a.stop case final stop?) return stop;
  final gap = b.s - a.e;
  return gap > 0.04 ? a.e + gap / 2 : math.max(a.s, b.s - 0.005);
}

/// Where few-word groups end: at a comma, else where the voice itself leaves
/// the most room, not after a short word (it belongs to the next: "in the |
/// garden"), and not too far from the middle.
List<int> _groupEnds(List<_Unit> all, int from, int to, bool spaced) {
  if (to - from < 1 ||
      (to - from + 1 <= _mostWords && all[to].e - all[from].s <= _longestS)) {
    return const [];
  }
  var best = -1;
  var bestScore = double.negativeInfinity;
  for (var i = from; i < to; i++) {
    final comma = _clauseEnd.hasMatch(all[i].text) ? 3 : 0;
    final room = (all[i + 1].s - all[i].e).clamp(0, 0.3) * 5;
    final short = spaced && comma == 0 && all[i].text.length <= 3 ? 0.8 : 0;
    final aside = ((i - from + 1) / (to - from + 1) - 0.5).abs() * 2;
    final score = comma + room - short - aside;
    if (score > bestScore) (best, bestScore) = (i, score);
  }
  return [
    ..._groupEnds(all, from, best, spaced),
    best,
    ..._groupEnds(all, best + 1, to, spaced),
  ];
}

/// One stop: at [at] in the chunk's audio (seconds), where the voice itself
/// is silent for [quiet] seconds already.
class Stop {
  const Stop(this.at, this.quiet);
  final double at, quiet;

  /// What is left to wait here when the voice speaks at [rate]; 0 when its
  /// own pause, at a comma say, is long enough.
  double waitS(Stops how, double rate) {
    final wait = how.silenceS - quiet / rate;
    return wait < 0.05 ? 0 : wait;
  }
}

/// The stops inside a sentence. [words]: only the sentence's own; [text]: the
/// chunk they are in; [ends]: where the reader's words end in it, in code
/// points (Chinese and Japanese, else null).
List<Stop> stopsIn(
  List<ChunkWord> words,
  Stops how,
  String language,
  String text,
  CodePoints codePoints, [
  Set<int>? ends,
]) {
  final all = _units(_whole(words, text, codePoints, ends), language);
  final after = how == Stops.words
      ? [for (var i = 0; i + 1 < all.length; i++) i]
      : _groupEnds(all, 0, all.length - 1, !_leansBack.containsKey(language));
  return [
    for (final i in after)
      Stop(
        _between(all[i], all[i + 1]),
        all[i].quiet ?? math.max(0, all[i + 1].s - all[i].e),
      ),
  ];
}
