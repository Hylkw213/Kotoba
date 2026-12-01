import 'dart:async';
import 'dart:io';

import 'package:flutter_test/flutter_test.dart';
import 'package:kotoba_companion/protocol/bundle.dart';
import 'package:kotoba_companion/protocol/kotoba_api.dart';
import 'package:kotoba_companion/protocol/models.dart';
import 'package:kotoba_companion/protocol/reverse_pool.dart';

import 'support/tls_server.dart';

void main() {
  final hasSsl = opensslAvailable;
  late TestCert cert;
  late FakeDesktop desk;
  late ReversePool pool;
  late Directory tmp;
  const creds = Credentials('dev1', 'sekret');

  setUpAll(() async {
    if (!hasSsl) return;
    cert = TestCert.generate();
    desk = await FakeDesktop.start(cert);
    pool = ReversePool(fingerprint: cert.fingerprint, ports: const [0]);
    await pool.start();
    await desk.keepDialing(pool.port!, n: 2);
    tmp = Directory.systemTemp.createTempSync('kotoba-dl');
  });
  tearDownAll(() async {
    if (!hasSsl) return;
    await desk.stop();
    await pool.close();
    cert.dispose();
    tmp.deleteSync(recursive: true);
  });

  KotobaApi api({Credentials? c = creds}) =>
      KotobaApi(pool: pool, credentials: c);

  group('pinned pool', () {
    test(
      'accepts the pinned certificate and sends the bearer header',
      () async {
        final h = await api().hello();
        expect(h.desktopId, 'desk-1');
        expect(desk.authHeaders.last, 'Bearer dev1.sekret');
      },
      skip: hasSsl ? false : opensslSkip,
    );

    test(
      'keep-alive reuses one pooled socket for sequential requests',
      () async {
        final before = desk.usedConnections;
        final a = api();
        for (var i = 0; i < 5; i++) {
          await a.hello();
        }
        expect(desk.usedConnections - before, lessThanOrEqualTo(1));
        a.close();
      },
      skip: hasSsl ? false : opensslSkip,
    );

    test('401 surfaces as ApiException', () async {
      await expectLater(
        api(c: const Credentials('x', 'y')).hello(),
        throwsA(isA<ApiException>().having((e) => e.status, 'status', 401)),
      );
    }, skip: hasSsl ? false : opensslSkip);
  });

  group('audio bundle', () {
    test(
      'parts arrive in order, split however the bytes come',
      () async {
        desk.bundleMode = 'serve';
        final got = <BundlePart>[];
        final ok = await api().chunkBundle(
          'd1',
          ['c0', 'c1', 'c2'],
          'k',
          'v',
          got.add,
        );
        expect(ok, true);
        expect(got.map((p) => p.id), ['c0', 'c1', 'c2']);
        expect([for (final p in got) p.ready], [true, false, true]);
        expect(got[2].audio!.length, 3002);
        expect(got[0].meta, {'words': []});
      },
      skip: hasSsl ? false : opensslSkip,
    );

    test(
      'an older desktop (proxy or api 404) means fetch part by part',
      () async {
        for (final m in ['proxy404', 'api404']) {
          desk.bundleMode = m;
          expect(
            await api().chunkBundle('d1', ['c0'], 'k', 'v', (_) {}),
            false,
            reason: m,
          );
        }
      },
      skip: hasSsl ? false : opensslSkip,
    );

    test(
      'a missing book is an error, not an older desktop',
      () async {
        desk.bundleMode = 'docGone';
        await expectLater(
          api().chunkBundle('d1', ['c0'], 'k', 'v', (_) {}),
          throwsA(isA<ApiException>().having((e) => e.status, 'status', 404)),
        );
        desk.bundleMode = 'serve';
      },
      skip: hasSsl ? false : opensslSkip,
    );
  });

  group('api', () {
    test('pair (no auth) good and bad code', () async {
      final r = await api(c: null).pair('goodcode', 'Test phone');
      expect(r.deviceId, 'dev1');
      expect(r.desktopName, 'Test Desktop');
      await expectLater(
        api(c: null).pair('nope', 'x'),
        throwsA(isA<ApiException>()),
      );
    }, skip: hasSsl ? false : opensslSkip);

    test('listDocs parses', () async {
      final d = await api().listDocs();
      expect(d.single.title, 'Moby Dick');
      expect(d.single.isReady, isTrue);
    }, skip: hasSsl ? false : opensslSkip);

    test(
      'download resumes a .part with Range and renames',
      () async {
        final dest = File('${tmp.path}/book.m4b');
        await File(
          '${dest.path}.part',
        ).writeAsBytes(desk.exportBytes.sublist(0, 30000));
        int? lastTotal;
        final f = await api().download(
          'e1',
          dest,
          onProgress: (d, t) => lastTotal = t,
        );
        expect(f.path, dest.path);
        expect(await dest.readAsBytes(), desk.exportBytes);
        expect(File('${dest.path}.part').existsSync(), isFalse);
        expect(lastTotal, desk.exportBytes.length);
      },
      skip: hasSsl ? false : opensslSkip,
    );

    test(
      'download: a .part that is already complete (416 bytes */N) is finished',
      () async {
        final dest = File('${tmp.path}/done.m4b');
        await File('${dest.path}.part').writeAsBytes(desk.exportBytes);
        await api().download('e1', dest);
        expect(await dest.readAsBytes(), desk.exportBytes);
      },
      skip: hasSsl ? false : opensslSkip,
    );

    test(
      'download: an oversized .part (416, wrong size) restarts from 0',
      () async {
        final dest = File('${tmp.path}/big.m4b');
        await File(
          '${dest.path}.part',
        ).writeAsBytes(List.filled(desk.exportBytes.length + 10, 1));
        await api().download('e1', dest);
        expect(await dest.readAsBytes(), desk.exportBytes);
      },
      skip: hasSsl ? false : opensslSkip,
    );

    test(
      'download: a 206 with the wrong start restarts instead of corrupting',
      () async {
        final dest = File('${tmp.path}/bad.m4b');
        await File(
          '${dest.path}.part',
        ).writeAsBytes(desk.exportBytes.sublist(0, 30000));
        desk.downloadQuirk = 'badRange';
        try {
          await api().download('e1', dest);
        } finally {
          desk.downloadQuirk = null;
        }
        expect(await dest.readAsBytes(), desk.exportBytes);
      },
      skip: hasSsl ? false : opensslSkip,
    );

    test(
      'download: no response headers times out; .part is kept',
      () async {
        final dest = File('${tmp.path}/hang.m4b');
        await File(
          '${dest.path}.part',
        ).writeAsBytes(desk.exportBytes.sublist(0, 500));
        desk.downloadQuirk = 'hang';
        try {
          await expectLater(
            api().download(
              'e1',
              dest,
              stall: const Duration(milliseconds: 300),
            ),
            throwsA(isA<TimeoutException>()),
          );
        } finally {
          desk.downloadQuirk = null;
        }
        expect(File('${dest.path}.part').lengthSync(), 500);
      },
      skip: hasSsl ? false : opensslSkip,
    );

    test(
      'download: a stalled body times out and stays resumable',
      () async {
        final dest = File('${tmp.path}/stall.m4b');
        desk.downloadQuirk = 'stallBody';
        try {
          await expectLater(
            api().download(
              'e1',
              dest,
              stall: const Duration(milliseconds: 500),
            ),
            throwsA(isA<TimeoutException>()),
          );
        } finally {
          desk.downloadQuirk = null;
        }
        expect(File('${dest.path}.part').lengthSync(), 20000);
        await api().download('e1', dest); // resumes
        expect(await dest.readAsBytes(), desk.exportBytes);
      },
      skip: hasSsl ? false : opensslSkip,
    );

    test(
      'download: cancel aborts immediately while stalled',
      () async {
        final dest = File('${tmp.path}/cancel.m4b');
        desk.downloadQuirk = 'stallBody';
        final token = CancelToken();
        try {
          final f = api().download(
            'e1',
            dest,
            cancel: token,
            stall: const Duration(seconds: 20),
          );
          final check = expectLater(f, throwsA(isA<TransferCancelled>()));
          await Future<void>.delayed(const Duration(milliseconds: 400));
          token.cancel();
          await check.timeout(const Duration(seconds: 3));
        } finally {
          desk.downloadQuirk = null;
        }
      },
      skip: hasSsl ? false : opensslSkip,
    );

    test(
      'concurrent requests use several pooled sockets at once',
      () async {
        desk.downloadDelay = const Duration(milliseconds: 300);
        desk.maxConcurrentRequests = 0;
        final a = api();
        try {
          final dests = [
            for (var i = 0; i < 3; i++) File('${tmp.path}/par$i.m4b'),
          ];
          await Future.wait([for (final d in dests) a.download('e1', d)]);
          for (final d in dests) {
            expect(await d.readAsBytes(), desk.exportBytes);
          }
          expect(desk.maxConcurrentRequests, 3);
        } finally {
          desk.downloadDelay = Duration.zero;
          a.close();
        }
      },
      skip: hasSsl ? false : opensslSkip,
    );

    test('timeline: body, and null on 404', () async {
      expect(await api().timelineJson('e1'), isNotNull);
      final t = await api().timeline('e1');
      expect(t!.durationMs, 1000);
      desk.timelineBody = null;
      expect(await api().timeline('e1'), isNull);
      expect(await api().timelineJson('e1'), isNull);
    }, skip: hasSsl ? false : opensslSkip);

    test('uploadDocument streams a multipart body', () async {
      final f = File('${tmp.path}/x.pdf')
        ..writeAsBytesSync(List.filled(200000, 65));
      var sent = 0;
      final d = await api().uploadDocument(f, onProgress: (s, t) => sent = s);
      expect(d.id, 'd2');
      expect(sent, 200000);
      expect(
        desk.lastUploadContentType,
        startsWith('multipart/form-data; boundary='),
      );
      expect(desk.lastUpload.length, greaterThan(200000));
      final text = String.fromCharCodes(desk.lastUpload.take(200));
      expect(text, contains('name="file"; filename="x.pdf"'));
    }, skip: hasSsl ? false : opensslSkip);
  });

  group('helpers', () {
    test('parseContentRange', () {
      final a = parseContentRange('bytes 100-199/1000')!;
      expect((a.start, a.end, a.total), (100, 199, 1000));
      final b = parseContentRange('bytes */1000')!;
      expect((b.start, b.total), (null, 1000));
      expect(parseContentRange('garbage'), isNull);
      expect(parseContentRange(null), isNull);
    });

    test(
      'sanitizeMultipartFilename strips quotes, CR/LF and control chars',
      () {
        expect(
          sanitizeMultipartFilename('a"b\r\nX-Evil: 1\x00.pdf'),
          'a_b__X-Evil: 1_.pdf',
        );
        expect(sanitizeMultipartFilename(''), 'book');
      },
    );
  });
}
