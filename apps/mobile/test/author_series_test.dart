import 'package:flutter_test/flutter_test.dart';
import 'package:kotoba_companion/logic/library_view.dart';
import 'package:kotoba_companion/protocol/models.dart';

DocSummary d(
  String id, {
  String? author,
  String? series,
  double? index,
  String status = 'ready',
}) => DocSummary(
  id: id,
  title: id,
  filename: '$id.epub',
  format: 'epub',
  status: status,
  hasCover: false,
  author: author,
  series: series,
  seriesIndex: index,
);

void main() {
  test('DocSummary parses author and series, tolerating old desktops', () {
    final a = DocSummary.fromJson({
      'id': 'a',
      'title': 'T',
      'filename': 'a.epub',
      'author': 'Ann',
      'series': 'Saga',
      'series_index': 2,
    });
    expect((a.author, a.series, a.seriesIndex), ('Ann', 'Saga', 2.0));
    final b = DocSummary.fromJson({'id': 'b', 'filename': 'b.pdf'});
    expect((b.author, b.series, b.seriesIndex), (null, null, null));
  });

  test('seriesLabel', () {
    expect(seriesLabel(d('x', series: 'Saga', index: 2)), 'Book 2 of Saga');
    expect(seriesLabel(d('x', series: 'Saga', index: 1.5)), 'Book 1.5 of Saga');
    expect(seriesLabel(d('x', series: 'Saga')), 'Saga');
    expect(seriesLabel(d('x')), isNull);
  });

  test('names sort as on the computer: accents and numbers', () {
    const sorted = [
      '“Emma”',
      '1984',
      'Apfel',
      'Band',
      'Band 2',
      'band 10',
      'Bände',
      'Émile',
      'Über Land',
      'Zebra',
      'Οδύσσεια',
      'Ёлка',
      'Книга',
    ];
    final docs = [for (final t in sorted.reversed) d(t, author: t, series: t)];
    expect(sortDocs(docs, LibrarySort.title).map((x) => x.id), sorted);
    for (final by in [LibrarySort.author, LibrarySort.series]) {
      expect(groupDocs(docs, by).map((g) => g.heading), sorted);
    }
    // Case and accents make no difference: the number in the series does.
    final saga = groupDocs([
      d('b', author: 'A', series: 'Saga', index: 2),
      d('a', author: 'A', series: 'SAGÁ', index: 1),
    ], LibrarySort.author);
    expect(saga.single.docs.map((x) => x.id), ['a', 'b']);
  });

  test('author grouping: series in order, unknown author last', () {
    final g = groupDocs([
      d('orphan'),
      d('b2', author: 'Isaac', series: 'Foundation', index: 2),
      d('b10', author: 'Isaac', series: 'Foundation', index: 10),
      d('solo', author: 'Isaac'),
      d('a', author: 'Ann'),
    ], LibrarySort.author);
    expect(g.map((x) => x.heading), ['Ann', 'Isaac', unknownAuthor]);
    expect(g[1].docs.map((x) => x.id), ['b2', 'b10', 'solo']);
  });

  test('series grouping', () {
    final g = groupDocs([
      d('x'),
      d('b', series: 'B', index: 1),
      d('a2', series: 'A', index: 2),
      d('a1', series: 'A', index: 1),
    ], LibrarySort.series);
    expect(g.map((x) => x.heading), ['A', 'B', noSeries]);
    expect(g[0].docs.map((x) => x.id), ['a1', 'a2']);
  });

  // #277: they keep their own section, after its ready books.
  test('books still being prepared come last in their own section', () {
    final g = groupDocs([
      d(
        'b1',
        author: 'Isaac',
        series: 'Foundation',
        index: 1,
        status: 'extracting',
      ),
      d('b2', author: 'Isaac', series: 'Foundation', index: 2),
      d('solo', author: 'Isaac'),
      d('new', status: 'uploaded'),
      d('orphan'),
    ], LibrarySort.author);
    expect(g.map((x) => x.heading), ['Isaac', unknownAuthor]);
    expect(g[0].docs.map((x) => x.id), ['b2', 'solo', 'b1']);
    expect(g[1].docs.map((x) => x.id), ['orphan', 'new']);

    final s = groupDocs([
      d('a1', series: 'A', index: 1, status: 'extracting'),
      d('a2', series: 'A', index: 2),
      d('z', status: 'extracting'),
      d('y'),
    ], LibrarySort.series);
    expect(s.map((x) => x.heading), ['A', noSeries]);
    expect(s[0].docs.map((x) => x.id), ['a2', 'a1']);
    expect(s[1].docs.map((x) => x.id), ['y', 'z']);
  });

  test('search matches author and series', () {
    final docs = [d('x', author: 'Isaac Asimov'), d('y', series: 'Dune')];
    expect(filterDocs(docs, 'asimov').map((e) => e.id), ['x']);
    expect(filterDocs(docs, 'dune').map((e) => e.id), ['y']);
  });
}
