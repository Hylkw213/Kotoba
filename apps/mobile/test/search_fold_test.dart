// Library search ignores accents, as the desktop's search does (#276).
import 'package:flutter_test/flutter_test.dart';
import 'package:kotoba_companion/logic/library_view.dart';
import 'package:kotoba_companion/logic/search_fold.dart';
import 'package:kotoba_companion/protocol/models.dart';

DocSummary book(String id, String title, {String? author, String? series}) =>
    DocSummary(
      id: id,
      title: title,
      filename: '$id.epub',
      format: 'epub',
      status: 'ready',
      hasCover: false,
      author: author,
      series: series,
    );

void main() {
  test('accents and case fold away', () {
    expect(foldForSearch('Café'), 'cafe');
    expect(foldForSearch('RÉSUMÉ Ångström'), 'resume angstrom');
    expect(foldForSearch('Tiếng Việt'), 'tieng viet');
    expect(
      foldForSearch('Straße Œuvre Ørsted Łódź'),
      'strasse oeuvre orsted lodz',
    );
    // Accents written apart (e + U+0301), as some files store them.
    expect(foldForSearch('Cafe\u0301'), 'cafe');
    expect(foldForSearch('don\u2019t'), "don't");
    // Other scripts are left as they are.
    expect(foldForSearch('本 Книга'), '本 книга');
  });

  test('"cafe" finds "Café" and the other way round', () {
    final docs = [
      book('a', 'Café de Flore'),
      book('b', 'Plain', author: 'Émile Zola'),
      book('c', 'Other', series: 'Les Misérables'),
      book('d', 'Cafe Society'),
    ];
    expect(filterDocs(docs, 'cafe').map((d) => d.id), ['a', 'd']);
    expect(filterDocs(docs, 'CAFÉ').map((d) => d.id), ['a', 'd']);
    expect(filterDocs(docs, 'emile').map((d) => d.id), ['b']);
    expect(filterDocs(docs, 'miserables').map((d) => d.id), ['c']);
    // Every word must match, but not across two fields.
    expect(filterDocs(docs, 'plain zola').map((d) => d.id), ['b']);
    expect(filterDocs(docs, 'plainemile'), isEmpty);
    expect(filterDocs(docs, 'null'), isEmpty);
  });
}
