import 'package:flutter_test/flutter_test.dart';
import 'package:kotoba_companion/logic/library_view.dart';
import 'package:kotoba_companion/protocol/models.dart';

DocSummary d(
  String id, {
  double? progress,
  String? pos,
  bool finished = false,
  String? author,
}) => DocSummary(
  id: id,
  title: id,
  filename: '$id.epub',
  format: 'epub',
  status: 'ready',
  hasCover: false,
  readingProgress: progress,
  positionSentenceId: pos,
  finished: finished,
  author: author,
);

void main() {
  test('a collection of the computer\'s, with or without its books', () {
    final c = PhoneCollection.fromJson({
      'id': 'k',
      'name': 'Sci-fi',
      'document_ids': ['b', 'a'],
    });
    expect((c.id, c.name), ('k', 'Sci-fi'));
    expect(c.bookIds, ['b', 'a']);
    expect(
      PhoneCollection.fromJson({'id': 'k', 'name': 'Sci-fi'}).bookIds,
      isEmpty,
    );
  });

  test('smart shelves split books three ways', () {
    final docs = [
      d('fresh'),
      d('mid', progress: 0.4),
      d('posonly', pos: 'b0:s1'),
      d('done', finished: true, progress: 0.2),
      d('end', progress: 0.999),
    ];
    List<String> ids(String s) =>
        filterShelf(docs, s).map((e) => e.id).toList();
    expect(ids(shelfInProgress), ['mid', 'posonly']);
    expect(ids(shelfFinished), ['done', 'end']);
    expect(ids(shelfNotStarted), ['fresh']);
    expect(filterShelf(docs, null), docs);
  });

  test('collection shelf filters and composes with grouping', () {
    final docs = [
      d('a', author: 'X'),
      d('b', author: 'Y'),
      d('c', author: 'X'),
    ];
    const collections = [
      PhoneCollection(id: 'm', name: 'M', bookIds: {'c'}),
      // 'gone' is on no list now: not shown.
      PhoneCollection(id: 'k', name: 'K', bookIds: {'c', 'a', 'gone'}),
    ];
    List<DocSummary> shelf(String id) =>
        filterShelf(docs, collectionShelf(id), collections: collections);
    final inK = shelf('k');
    expect(inK.map((e) => e.id), ['a', 'c']);
    final g = groupDocs(inK, LibrarySort.author);
    expect(g.map((x) => x.heading), ['X']);
    expect(shelf('zzz'), isEmpty);
  });

  test('"On this phone" holds the books that play without the computer', () {
    final docs = [d('a'), d('b'), d('c')];
    expect(
      filterShelf(docs, shelfOnPhone, onPhone: {'b', 'c'}).map((e) => e.id),
      ['b', 'c'],
    );
    expect(filterShelf(docs, shelfOnPhone), isEmpty);
  });
}
