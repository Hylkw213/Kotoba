import 'dart:convert';
import 'dart:io';

import 'package:flutter_test/flutter_test.dart';
import 'package:kotoba_companion/player/read_along_model.dart';
import 'package:kotoba_companion/protocol/text_models.dart';
import 'package:kotoba_companion/storage/json_file.dart';

List<int> _ids(Object? j) => [for (final x in j as List) x as int];

void main() {
  test(
    'a big JSON file is parsed on a helper isolate, a small one here',
    () async {
      final dir = Directory.systemTemp.createTempSync('kotoba-json');
      addTearDown(() => dir.deleteSync(recursive: true));
      final small = File('${dir.path}/s.json')..writeAsStringSync('[1,2,3]');
      expect(await readJsonFile(small.path, _ids), [1, 2, 3]);
      final n = kOffloadBytes ~/ 4;
      final big = File('${dir.path}/b.json')
        ..writeAsStringSync(jsonEncode(List.generate(n, (i) => i)));
      expect(big.lengthSync(), greaterThan(kOffloadBytes));
      final got = await readJsonFile(big.path, _ids);
      expect(got.length, n);
      expect(got.last, n - 1);
    },
  );

  test('a big book\'s text index is built off the UI isolate', () async {
    final chunks = [
      for (var i = 0; i < kOffloadChunks + 10; i++)
        TextChunk(id: 'c$i', index: i, text: 'One. Two? Three!'),
    ];
    final idx = await buildReadAlongIndex(chunks);
    expect(idx.entries.length, chunks.length);
    expect(idx.entries.first.sentences.length, 3);
  });
}
