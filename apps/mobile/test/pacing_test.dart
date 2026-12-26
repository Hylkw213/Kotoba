// Where to stop inside a sentence for language learners (#325): the same
// cases as the desktop's (`apps/web/src/player/pacing.test.ts`).
import 'package:flutter_test/flutter_test.dart';
import 'package:kotoba_companion/player/logic/pacing.dart';
import 'package:kotoba_companion/protocol/code_points.dart';
import 'package:kotoba_companion/protocol/text_models.dart';

void main() {
  /// Words of 0.3 s, one after another, [gaps] silent after word n.
  List<Stop> stops(
    List<String> text,
    Stops how,
    String language, {
    Map<int, double> gaps = const {},
    Map<int, double> lengths = const {},
    List<double>? stopAt,
    String between = ' ',
    List<int>? starts,
    String? written,
    Set<int>? ends,
  }) {
    var t = 0.0, at = 0;
    final words = <ChunkWord>[];
    for (final (i, w) in text.indexed) {
      final end = t + (lengths[i] ?? 0.3);
      if (starts != null) at = starts[i];
      words.add(ChunkWord(t, end, at, at + w.length, stop: stopAt?[i]));
      t = end + (gaps[i] ?? 0);
      at += w.length + between.length;
    }
    final all = written ?? text.join(between);
    return stopsIn(words, how, language, all, CodePoints(all), ends);
  }

  List<double> at(List<Stop> s) => [
    for (final x in s) (x.at * 100).round() / 100,
  ];

  test('after every word but the last, in the silence when there is one', () {
    expect(
      at(stops(['De', 'vos', 'liep'], Stops.words, 'nl', gaps: {0: 0.2})),
      [0.4, 0.8],
    );
  });

  test('are as long to the ear everywhere', () {
    final s = stops(
      ['Un', 'extraordinariamente', 'largo,', 'sí'],
      Stops.words,
      'es',
      gaps: {1: 0.1, 2: 0.3},
      lengths: {1: 1.4},
    );
    for (final x in s) {
      expect(x.waitS(Stops.words, 0.75) + x.quiet / 0.75, closeTo(0.5, 1e-6));
    }
    expect(const Stop(1, 0.45).waitS(Stops.words, 0.75), 0);
  });

  test('not after a word too short to hear, nor at loose punctuation', () {
    expect(
      at(
        stops(['pan', 'y', 'agua', '—'], Stops.words, 'es', lengths: {1: 0.08}),
      ),
      [0.3],
    );
  });

  test('keeps Japanese and Chinese particles with their word', () {
    expect(
      stops(
        ['きつね', 'は', '庭', 'に', '入り', 'ました'],
        Stops.words,
        'ja',
        between: '',
      ),
      hasLength(2),
    );
    expect(
      stops(['我', '的', '书'], Stops.words, 'zh', between: ''),
      hasLength(1),
    );
  });

  test('stops only where a word of the reader ends', () {
    expect(
      at(
        stops(
          ['すか', 'せた', 'きつね'],
          Stops.words,
          'ja',
          starts: [0, 2, 5],
          written: 'すかせた、きつね',
          ends: {4, 8},
        ),
      ),
      [0.6],
    );
  });

  test('stops where the computer says, after what stays together', () {
    expect(
      at(
        stops(
          ['きつね', 'は', '庭', 'に'],
          Stops.words,
          'ja',
          between: '',
          stopAt: [0.31, 0.62, 0.93, 1.2],
        ),
      ),
      [0.62],
    );
  });

  test('groups a few words, at a comma first; a short one stays whole', () {
    final s = at(
      stops(
        ['He', 'took', 'a', 'few', 'steps', 'back,', 'ran,', 'and', 'jumped'],
        Stops.groups,
        'en',
      ),
    );
    expect(s, contains(1.8)); // "back, | ran"
    expect(s, isNot(contains(0.9))); // "a | few"
    expect(s.length, lessThan(5));
    expect(stops(['Dat', 'is', 'goed'], Stops.groups, 'nl'), isEmpty);
    expect(stops([], Stops.words, 'nl'), isEmpty);
  });
}
