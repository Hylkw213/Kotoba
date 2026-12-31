import 'dart:async';
import 'dart:io';

import 'package:flutter_test/flutter_test.dart';
import 'package:kotoba_companion/protocol/download_api.dart';
import 'package:kotoba_companion/protocol/kotoba_api.dart';
import 'package:kotoba_companion/protocol/models.dart';
import 'package:kotoba_companion/protocol/reverse_pool.dart';
import 'package:kotoba_companion/protocol/text_models.dart';

import 'support/tls_server.dart';

void main() {
  final hasSsl = opensslAvailable;
  late TestCert cert;
  late FakeDesktop desk;

  setUp(() async {
    if (!hasSsl) return;
    cert = TestCert.generate();
    desk = await FakeDesktop.start(cert);
  });
  tearDown(() async {
    if (!hasSsl) return;
    await desk.stop();
    cert.dispose();
  });

  test('accepts the pinned certificate and parks the socket', () async {
    final pool = ReversePool(fingerprint: cert.fingerprint, ports: const [0]);
    addTearDown(pool.close);
    await pool.start();
    expect(await desk.dial(pool.port!), isTrue);
    await pool.whenAvailable(const Duration(seconds: 2));
    expect(pool.idleCount, 1);
    final s = await pool.take();
    expect(pool.idleCount, 0);
    expect(pool.leasedCount, 1);
    s.destroy();
  }, skip: hasSsl ? false : opensslSkip);

  test('take hands out the newest socket first (#345)', () async {
    final pool = ReversePool(fingerprint: cert.fingerprint, ports: const [0]);
    addTearDown(pool.close);
    await pool.start();
    final mine = <SecureSocket>[];
    for (var i = 0; i < 2; i++) {
      final raw = await Socket.connect(
        InternetAddress.loopbackIPv4,
        pool.port!,
      );
      mine.add(await SecureSocket.secureServer(raw, cert.serverContext()));
    }
    addTearDown(() {
      for (final m in mine) {
        m.destroy();
      }
    });
    while (pool.idleCount < 2) {
      await Future<void>.delayed(const Duration(milliseconds: 10));
    }
    // The older one may be dead after a dropped link; the newest is not.
    final s = await pool.take();
    expect(s.remotePort, mine.last.port);
    s.destroy();
  }, skip: hasSsl ? false : opensslSkip);

  test(
    'rejects a different fingerprint (no system CA fallback) and closes the socket',
    () async {
      final pool = ReversePool(fingerprint: '0' * 64, ports: const [0]);
      addTearDown(pool.close);
      await pool.start();
      expect(await desk.dial(pool.port!), isFalse);
      await Future<void>.delayed(const Duration(milliseconds: 200));
      expect(pool.idleCount, 0);
      await expectLater(
        pool.take(timeout: const Duration(milliseconds: 200)),
        throwsA(isA<SocketException>()),
      );
    },
    skip: hasSsl ? false : opensslSkip,
  );

  test(
    'a peer that never answers the handshake does not block later connections',
    () async {
      final pool = ReversePool(
        fingerprint: cert.fingerprint,
        ports: const [0],
        handshakeTimeout: const Duration(milliseconds: 200),
      );
      addTearDown(pool.close);
      await pool.start();
      final silent = await Socket.connect(
        InternetAddress.loopbackIPv4,
        pool.port!,
      );
      addTearDown(silent.destroy);
      silent.listen((_) {}, onError: (_) {});
      await Future<void>.delayed(const Duration(milliseconds: 500));
      expect(pool.idleCount, 0);
      expect(await desk.dial(pool.port!), isTrue);
      await pool.whenAvailable(const Duration(seconds: 2));
      expect(pool.idleCount, 1);
    },
    skip: hasSsl ? false : opensslSkip,
  );

  // Opens a silent TCP connection from [src]; completes true once the pool
  // closes it on us (dropped at accept), false if still open after 300 ms.
  Future<bool> silentDropped(int port, String src) async {
    final sock = await Socket.connect(
      InternetAddress.loopbackIPv4,
      port,
      sourceAddress: InternetAddress(src),
    );
    addTearDown(sock.destroy);
    final dropped = Completer<bool>();
    sock.listen(
      (_) {},
      onError: (_) {},
      onDone: () {
        if (!dropped.isCompleted) dropped.complete(true);
      },
    );
    return dropped.future.timeout(
      const Duration(milliseconds: 300),
      onTimeout: () => false,
    );
  }

  test(
    'limits are per remote IP: a flooding host only exhausts its own quota',
    () async {
      final pool = ReversePool(
        fingerprint: cert.fingerprint,
        ports: const [0],
        handshakeTimeout: const Duration(seconds: 30),
        maxPendingPerIp: 2,
      );
      addTearDown(pool.close);
      await pool.start();
      // 127.0.0.2 opens 5 silent connections: 2 are held, 3 are dropped.
      final res = [
        for (var i = 0; i < 5; i++)
          await silentDropped(pool.port!, '127.0.0.2'),
      ];
      expect(res.where((d) => d).length, 3);
      // The real desktop (another address) is not affected.
      expect(await desk.dial(pool.port!), isTrue);
      await pool.whenAvailable(const Duration(seconds: 2));
      expect(pool.idleCount, 1);
    },
    skip: hasSsl ? false : opensslSkip,
  );

  test(
    'an address that completed a pinned handshake is exempt from the global cap',
    () async {
      final pool = ReversePool(
        fingerprint: cert.fingerprint,
        ports: const [0],
        handshakeTimeout: const Duration(seconds: 30),
        maxPending: 1,
      );
      addTearDown(pool.close);
      await pool.start();
      expect(await desk.dial(pool.port!), isTrue); // 127.0.0.1 is now trusted
      await pool.whenAvailable(const Duration(seconds: 2));
      expect(
        await silentDropped(pool.port!, '127.0.0.2'),
        isFalse,
      ); // fills the global cap
      expect(
        await silentDropped(pool.port!, '127.0.0.3'),
        isTrue,
      ); // stranger: dropped
      final before = pool.idleCount;
      expect(await desk.dial(pool.port!), isTrue); // trusted: still served
      final deadline = DateTime.now().add(const Duration(seconds: 2));
      while (pool.idleCount <= before && DateTime.now().isBefore(deadline)) {
        await Future<void>.delayed(const Duration(milliseconds: 20));
      }
      expect(pool.idleCount, greaterThan(before));
    },
    skip: hasSsl ? false : opensslSkip,
  );

  test(
    'stop() frees the port and drops sockets; start() works again',
    () async {
      final pool = ReversePool(fingerprint: cert.fingerprint, ports: const [0]);
      addTearDown(pool.close);
      await pool.start();
      final port = pool.port!;
      await desk.dial(port);
      await pool.whenAvailable(const Duration(seconds: 2));
      await pool.stop();
      expect(pool.isListening, isFalse);
      expect(pool.idleCount, 0);
      await expectLater(
        Socket.connect(InternetAddress.loopbackIPv4, port),
        throwsA(isA<SocketException>()),
      );
      await pool.start();
      expect(pool.isListening, isTrue);
    },
    skip: hasSsl ? false : opensslSkip,
  );

  test('falls back to the next port when the first is busy', () async {
    final blocker = await ServerSocket.bind(InternetAddress.anyIPv4, 0);
    addTearDown(blocker.close);
    final free = await ServerSocket.bind(InternetAddress.anyIPv4, 0);
    final freePort = free.port;
    await free.close();
    final pool = ReversePool(
      fingerprint: 'a' * 64,
      ports: [blocker.port, freePort],
    );
    addTearDown(pool.close);
    expect(await pool.start(), freePort);
  });

  test('hello over the pool drives the connected state', () async {
    final pool = ReversePool(fingerprint: cert.fingerprint, ports: const [0]);
    addTearDown(pool.close);
    await pool.start();
    final states = <bool>[];
    pool.connectedChanges.listen(states.add);
    await desk.keepDialing(pool.port!, n: 2);
    await pool.whenAvailable(const Duration(seconds: 2));
    expect(pool.isConnected, isFalse); // sockets but no hello yet
    final api = KotobaApi(
      pool: pool,
      credentials: const Credentials('dev1', 'sekret'),
    );
    addTearDown(api.close);
    final h = await api.hello();
    pool.noteHello();
    expect(h.desktopId, 'desk-1');
    expect(pool.isConnected, isTrue);
    expect(states, [true]);
    await pool.stop();
    expect(pool.isConnected, isFalse);
  }, skip: hasSsl ? false : opensslSkip);

  test(
    'take waits for a socket that arrives later; times out otherwise',
    () async {
      final pool = ReversePool(fingerprint: cert.fingerprint, ports: const [0]);
      addTearDown(pool.close);
      await pool.start();
      final f = pool.take(timeout: const Duration(seconds: 3));
      await Future<void>.delayed(const Duration(milliseconds: 100));
      await desk.dial(pool.port!);
      final s = await f;
      s.destroy();
      await expectLater(
        pool.take(timeout: const Duration(milliseconds: 100)),
        throwsA(isA<SocketException>()),
      );
    },
    skip: hasSsl ? false : opensslSkip,
  );

  test(
    'a request that was given up on takes no socket; a hello goes first',
    () async {
      final pool = ReversePool(fingerprint: cert.fingerprint, ports: const [0]);
      addTearDown(pool.close);
      await pool.start();
      final uri = Uri.parse('http://kotoba/x');
      final gone = pool.createHttpClient(maxConnections: 1, first: true);
      gone.getUrl(uri).ignore();
      await Future<void>.delayed(const Duration(milliseconds: 50));
      gone.close(force: true);
      final order = <String>[];
      final other = pool.take().then((s) {
        order.add('other');
        s.destroy();
      });
      final hello = pool.take(first: true).then((s) {
        order.add('hello');
        s.destroy();
      });
      await desk.dial(pool.port!);
      await hello;
      expect(order, ['hello']);
      await desk.dial(pool.port!);
      await other;
      expect(order, ['hello', 'other']);
    },
    skip: hasSsl ? false : opensslSkip,
  );

  test(
    'an abandoned request does not leak an uncaught SocketException',
    () async {
      final pool = ReversePool(
        fingerprint: 'ab',
        ports: const [0],
        takeTimeout: const Duration(milliseconds: 50),
      );
      addTearDown(pool.close);
      final uncaught = <Object>[];
      await runZonedGuarded(() async {
        final client = pool.createHttpClient();
        // A request that gives up (its own timeout) before a socket arrives.
        await client
            .getUrl(Uri.parse('http://kotoba/x'))
            .timeout(const Duration(milliseconds: 20))
            .then<void>((_) {}, onError: (Object _) {});
        await Future<void>.delayed(const Duration(milliseconds: 300));
        client.close(force: true);
      }, (e, _) => uncaught.add(e));
      expect(uncaught, isEmpty);
    },
  );

  test(
    'more requests at once than the desktop has sockets all succeed',
    () async {
      // The desktop dials at most 8 sockets per phone. Many books downloading
      // together used to ask it for a 9th that never came ("No connection
      // from the desktop within 10s").
      final pool = ReversePool(
        fingerprint: cert.fingerprint,
        ports: const [0],
        takeTimeout: const Duration(seconds: 2),
      );
      addTearDown(pool.close);
      await pool.start();
      desk
        ..maxSockets = 8
        ..docsDelay = const Duration(milliseconds: 300);
      await desk.keepDialing(pool.port!, n: 2);
      await pool.whenAvailable(const Duration(seconds: 2));
      final api = KotobaApi(
        pool: pool,
        credentials: const Credentials('dev1', 'sekret'),
      );
      addTearDown(api.close);
      final results = await Future.wait([
        for (var i = 0; i < 20; i++) api.listDocs(),
      ]);
      expect(results, hasLength(20));
      expect(
        desk.maxConcurrentRequests,
        lessThanOrEqualTo(ReversePool.maxClientConnections),
      );
    },
    skip: hasSsl ? false : opensslSkip,
    timeout: const Timeout(Duration(seconds: 30)),
  );

  test('a destroyed leased socket stops counting as leased', () async {
    // HttpClient-destroyed sockets don't always complete `done`; a stress
    // run showed 20 "leased" with 8 real connections.
    final pool = ReversePool(fingerprint: cert.fingerprint, ports: const [0]);
    addTearDown(pool.close);
    await pool.start();
    await desk.dial(pool.port!);
    await pool.whenAvailable(const Duration(seconds: 2));
    final s = await pool.take();
    expect(pool.leasedCount, 1);
    s.destroy();
    expect(pool.leasedCount, 0);
  }, skip: hasSsl ? false : opensslSkip);

  test(
    'synthesis/all shares the client: no socket beyond its 6',
    () async {
      // It used a client of its own, which needed a socket the desktop no
      // longer had with many books starting at once: each waited 10 s,
      // failed, and the app took the desktop for gone.
      final pool = ReversePool(
        fingerprint: cert.fingerprint,
        ports: const [0],
        takeTimeout: const Duration(seconds: 2),
      );
      addTearDown(pool.close);
      await pool.start();
      desk
        ..maxSockets = ReversePool.maxClientConnections
        ..docsDelay = const Duration(milliseconds: 300);
      await desk.keepDialing(pool.port!, n: 2);
      await pool.whenAvailable(const Duration(seconds: 2));
      final api = KotobaApi(
        pool: pool,
        credentials: const Credentials('dev1', 'sekret'),
      );
      addTearDown(api.close);
      final d = KotobaDownloadApi(api);
      final results = await Future.wait([
        for (var i = 0; i < 12; i++) api.listDocs(),
        for (var i = 0; i < 4; i++) d.synthesizeAll('d1'),
      ]);
      expect(results.skip(12), everyElement(true));
      expect(desk.synthesizeAllBodies, everyElement(''));
    },
    skip: hasSsl ? false : opensslSkip,
    timeout: const Timeout(Duration(seconds: 30)),
  );

  test("a book's parts come compressed, once for their text too (#354)", () async {
    final pool = ReversePool(fingerprint: cert.fingerprint, ports: const [0]);
    addTearDown(pool.close);
    await pool.start();
    await desk.keepDialing(pool.port!, n: 2);
    await pool.whenAvailable(const Duration(seconds: 2));
    final api = KotobaApi(
      pool: pool,
      credentials: const Credentials('dev1', 'sekret'),
    );
    addTearDown(api.close);

    Future<int> get() async {
      var text = <TextChunk>[];
      final chunks = await api.getChunks('d1', onText: (t) => text = t);
      expect(chunks, hasLength(500));
      expect(text.last.text, 'Één zin, 日本語. 499');
      expect(chunks.last.textLength, text.last.text.length);
      return desk.chunkListBytes;
    }

    final packed = await get();
    desk.compresses = false; // an older desktop
    expect(await get(), greaterThan(4 * packed));
  }, skip: hasSsl ? false : opensslSkip);
}
