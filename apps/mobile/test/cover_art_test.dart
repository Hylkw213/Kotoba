import 'dart:io';

import 'package:flutter_test/flutter_test.dart';
import 'package:kotoba_companion/player/cover_art.dart';

void main() {
  test('a saved cover is handed out through the uri mapper', () async {
    final tmp = Directory.systemTemp.createTempSync('kotoba_cover');
    addTearDown(() => tmp.deleteSync(recursive: true));
    final saved = File('${tmp.path}/covers/doc-1.img')
      ..createSync(recursive: true);
    final uri = await coverArtUri(
      docId: 'doc-1',
      saved: saved,
      cacheDir: Directory('${tmp.path}/art'),
      api: () => null,
      toUri: (f) =>
          Uri(scheme: 'content', host: coverAuthority, path: f.absolute.path),
    );
    expect(uri!.scheme, 'content');
    expect(uri.host, coverAuthority);
    expect(uri.path, saved.absolute.path);
  });

  test('off Android the uri is a plain file uri', () {
    expect(coverUriFor(File('/a/b.img')), Uri.file('/a/b.img'));
  });
}
