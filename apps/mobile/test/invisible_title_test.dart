// A title made only of invisible characters is no title (#275): the phone
// shows the file name, or "Untitled", instead of a blank line.
import 'dart:io';

import 'package:flutter_test/flutter_test.dart';
import 'package:kotoba_companion/protocol/models.dart';
import 'package:kotoba_companion/protocol/visible_text.dart';
import 'package:kotoba_companion/state/local_books.dart';

import 'support/epub_builder.dart';

// Zero-width space, joiner, word joiner, byte order mark, soft hyphen, a
// left-to-right mark and a tag character: `trim()` keeps every one.
const _invisible = '\u200B\u200D\u2060\uFEFF\u00AD\u200E\u{E0041}';

void main() {
  test('visibleText drops invisible characters at the ends only', () {
    expect(_invisible.trim(), isNotEmpty); // what went wrong
    expect(visibleText(_invisible), '');
    expect(visibleText(' \u200B The Mill\u200B '), 'The Mill');
    expect(visibleText('Zero\u200Bwidth'), 'Zero\u200Bwidth');
    // A joined emoji is visible, joiners and all.
    expect(visibleText('\u{1F469}\u200D\u{1F52C}'), '\u{1F469}\u200D\u{1F52C}');
  });

  test('bookTitle falls back to the file name, then "Untitled"', () {
    expect(bookTitle('The Mill', 'mill.pdf'), 'The Mill');
    expect(bookTitle(_invisible, 'mill.pdf'), 'mill.pdf');
    expect(bookTitle(null, 'mill.pdf'), 'mill.pdf');
    expect(bookTitle(_invisible, _invisible), 'Untitled');
    expect(bookTitle('', ''), 'Untitled');
  });

  test("a desktop book with an invisible title shows its file name", () {
    DocSummary doc(Object? title) => DocSummary.fromJson({
      'id': 'doc-1',
      'title': title,
      'filename': 'jekyll.epub',
    });
    expect(doc(_invisible).title, 'jekyll.epub');
    expect(doc(null).title, 'jekyll.epub');
    expect(doc('Jekyll and Hyde').title, 'Jekyll and Hyde');
  });

  group('a book added on the phone', () {
    late Directory dir;
    setUp(() => dir = Directory.systemTemp.createTempSync('kotoba-title'));
    tearDown(() => dir.deleteSync(recursive: true));

    test('with an invisible title is named after its file', () async {
      final path = '${dir.path}/in.epub';
      File(path).writeAsBytesSync(
        epubOf({'a.xhtml': page('<p>Hello there.</p>')}, title: _invisible),
      );
      final doc = await LocalBooks(
        baseDir: dir,
      ).add(path, filename: 'The Mill.epub');
      expect(doc.title, 'The Mill');
    });
  });
}
