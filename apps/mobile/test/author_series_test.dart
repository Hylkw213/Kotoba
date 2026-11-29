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

  test('search matches author and series', () {
    final docs = [d('x', author: 'Isaac Asimov'), d('y', series: 'Dune')];
    expect(filterDocs(docs, 'asimov').map((e) => e.id), ['x']);
    expect(filterDocs(docs, 'dune').map((e) => e.id), ['y']);
  });
}
