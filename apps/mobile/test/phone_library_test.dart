// The computer's books on this phone (#344): kept across starts, brought up
// to date by the computer's list, never dropped by it.
import 'dart:convert';
import 'dart:io';

import 'package:flutter_test/flutter_test.dart';
import 'package:kotoba_companion/protocol/models.dart';
import 'package:kotoba_companion/state/phone_library.dart';

DocSummary _doc(String id, {String title = 'Book', double progress = 0}) =>
    DocSummary(
      id: id,
      title: title,
      filename: '$id.epub',
      format: 'epub',
      status: 'ready',
      hasCover: false,
      readingProgress: progress,
    );

void main() {
  late Directory tmp;
  late File file;
  setUp(() {
    tmp = Directory.systemTemp.createTempSync('kotoba_library');
    file = File('${tmp.path}/phone_library.json');
  });
  tearDown(() => tmp.deleteSync(recursive: true));

  test('kept across starts, newest first; the seed only counts once', () async {
    var seeded = 0;
    List<DocSummary> seed() {
      seeded++;
      return [_doc('old')];
    }

    final a = PhoneLibrary(file: file, seed: seed);
    expect(a.ids, {'old'});
    await Future<void>.delayed(const Duration(milliseconds: 2));
    await a.add(_doc('new', title: 'New'));
    expect([for (final d in a.docs) d.id], ['new', 'old']);

    final b = PhoneLibrary(file: file, seed: seed);
    expect(seeded, 1);
    expect([for (final d in b.docs) d.id], ['new', 'old']);
    expect(b.doc('new')!.title, 'New');
  });

  test(
    'refresh takes the computer\'s details and keeps what it lost',
    () async {
      final l = PhoneLibrary(file: file);
      await l.addAll([_doc('a'), _doc('b')]);
      var told = 0;
      l.addListener(() => told++);
      await l.refresh([_doc('a', title: 'Renamed', progress: .5), _doc('c')]);
      expect(told, 1);
      expect(l.doc('a')!.title, 'Renamed');
      expect(l.doc('a')!.readingProgress, .5);
      expect(l.contains('b'), isTrue); // gone from the computer, still here
      expect(l.contains('c'), isFalse); // never sent
      await l.refresh([_doc('a', title: 'Renamed', progress: .5)]);
      expect(told, 1); // nothing new
    },
  );

  test('remove takes it out for good', () async {
    final l = PhoneLibrary(file: file);
    await l.add(_doc('a'));
    await l.remove('a');
    expect(l.ids, isEmpty);
    expect(PhoneLibrary(file: file).ids, isEmpty);
  });

  test('an unreadable file starts again from the seed', () {
    file.writeAsStringSync('{not json');
    final l = PhoneLibrary(file: file, seed: () => [_doc('x')]);
    expect(l.ids, {'x'});
    // Kept aside, not written over.
    expect(File('${file.path}.bad').readAsStringSync(), '{not json');
  });

  test('a file broken halfway is not half read', () {
    file.writeAsStringSync(
      jsonEncode([
        {'doc': _doc('a').toJson(), 'added_at': '2026-12-01T00:00:00Z'},
        {'doc': 'broken'},
      ]),
    );
    final l = PhoneLibrary(file: file, seed: () => [_doc('x')]);
    expect(l.ids, {'x'});
  });
}
