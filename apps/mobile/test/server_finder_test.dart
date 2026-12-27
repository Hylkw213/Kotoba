// An always-on server (#166) over real sockets: finding it, signing in, and
// staying connected. The screens are in server_sign_in_test.dart.
import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'package:flutter_test/flutter_test.dart';
import 'package:kotoba_companion/platform.dart';
import 'package:kotoba_companion/protocol/models.dart';
import 'package:kotoba_companion/protocol/server_address.dart';
import 'package:kotoba_companion/protocol/server_finder.dart';
import 'package:kotoba_companion/state/app_state.dart';
import 'package:kotoba_companion/storage/stores.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'support/tls_server.dart';

class _Online implements NetworkWatcher {
  @override
  Stream<bool> get changes => const Stream.empty();
  @override
  Future<bool> current() async => true;
}

Future<void> waitFor(bool Function() ok) async {
  final from = StackTrace.current;
  final t = Stopwatch()..start();
  while (!ok()) {
    if (t.elapsed.inSeconds > 10) fail('waited too long: $from');
    await Future<void>.delayed(const Duration(milliseconds: 20));
  }
}

void main() {
  test('addresses, as people type them', () {
    String read(String s) => ServerAddress.parse(s).toString();
    expect(read(' 192.168.1.20 '), '192.168.1.20');
    expect(read('192.168.1.20:47800'), '192.168.1.20');
    expect(read('https://shelf.local:5000/books'), 'shelf.local:5000');
    for (final bad in ['', 'my server', '1.2.3.4:99999', '1.2.3.4:x', '::1']) {
      expect(() => read(bad), throwsFormatException, reason: bad);
    }
  });

  group('a server', () {
    final skip = opensslAvailable ? false : opensslSkip;
    late TestCert cert;
    late FakeDesktop desk;
    late ServerAddress at;
    final apps = <AppState>[];

    Future<AppState> phone({
      ServerFinder Function()? finder,
      Duration liveness = const Duration(milliseconds: 200),
    }) async {
      final app = AppState(
        desktopStore: DesktopStore(await SharedPreferences.getInstance()),
        credentialStore: MemoryCredentialStore(),
        helloRetry: const Duration(milliseconds: 100),
        lostGrace: const Duration(milliseconds: 100),
        makeFinder: finder ?? ServerFinder.new,
        network: _Online(), // turns on the check that the server is there
        livenessInterval: liveness,
      );
      apps.add(app);
      await app.init();
      return app;
    }

    setUp(() async {
      if (!opensslAvailable) return;
      SharedPreferences.setMockInitialValues({});
      cert = TestCert.generate();
      desk = await FakeDesktop.start(cert);
      desk.password = 'correct horse';
      at = ServerAddress('127.0.0.1', await desk.listen());
    });
    tearDown(() async {
      if (!opensslAvailable) return;
      for (final a in apps) {
        a.dispose();
      }
      apps.clear();
      await desk.stop();
      cert.dispose();
    });

    test('says who it is; other things say they are no server', () async {
      final s = await ServerFinder.ask(at);
      expect((s.name, s.id, s.fp), ('Shelf', 'desk-1', cert.fingerprint));

      desk.serverName = 'My\n\nshelf ${'x' * 300}';
      final long = (await ServerFinder.ask(at)).name;
      expect(long, startsWith('My shelf x'));
      expect(long.length, 60);

      desk.password = null; // the desktop app
      await expectLater(ServerFinder.ask(at), throwsFormatException);
      final plain = await HttpServer.bind('127.0.0.1', 0);
      addTearDown(() => plain.close(force: true));
      await expectLater(
        ServerFinder.ask(ServerAddress('127.0.0.1', plain.port)),
        throwsException, // it may just wait: a time-out
      );
    }, skip: skip);

    /// Answers on UDP for the server at [to].
    Future<RawDatagramSocket> answering(int Function() to) async {
      final udp = await RawDatagramSocket.bind('127.0.0.1', 0);
      udp.listen((_) {
        final d = udp.receive();
        if (d == null) return;
        expect(utf8.decode(d.data), 'kotoba-server?');
        udp.send(utf8.encode('junk'), d.address, d.port);
        final a = jsonEncode({'kotoba': 1, 'id': 'x', 'port': to()});
        udp.send(utf8.encode(a), d.address, d.port);
      });
      addTearDown(udp.close);
      return udp;
    }

    test('is found, once', () async {
      final udp = await answering(() => at.port);
      final finder = ServerFinder(
        port: udp.port,
        targets: [
          InternetAddress('203.0.113.1'), // maybe no route: no harm
          InternetAddress.loopbackIPv4,
        ],
        every: const Duration(milliseconds: 50),
      );
      addTearDown(finder.close);
      await finder.start();
      await waitFor(() => finder.servers.isNotEmpty);
      await Future<void>.delayed(const Duration(milliseconds: 300));
      expect(finder.servers.single.address, at);
    }, skip: skip);

    test('password, connected, back after a restart, signed out', () async {
      final app = await phone();
      final server = await ServerFinder.ask(at);
      await expectLater(
        app.signIn(server, 'wrong'),
        throwsA(isA<ApiException>().having((e) => e.status, 'status', 401)),
      );
      expect(app.isPaired, isFalse);
      await app.signIn(server, 'correct horse');
      expect(app.isConnected, isTrue);
      expect((await app.api!.listDocs()).single.title, 'Moby Dick');
      // More requests at once than sockets kept ready.
      await Future.wait([for (var i = 0; i < 12; i++) app.api!.listDocs()]);

      await desk.hangUp();
      await waitFor(() => app.status == ConnStatus.searching);
      await desk.listen(at.port);
      await waitFor(() => app.isConnected);

      // Closed and opened again: from what was stored.
      final stored = app.desktopStore.load()!;
      expect(stored.addresses, [at]);
      await app.forget();
      expect(desk.paths, contains('DELETE /phone/v1/device'));
      expect(app.isPaired, isFalse);
      await app.desktopStore.save(stored);
      await app.credentialStore.save(const Credentials('dev1', 'sekret'));
      final again = AppState(
        desktopStore: app.desktopStore,
        credentialStore: app.credentialStore,
        helloRetry: const Duration(milliseconds: 100),
      );
      apps.add(again);
      await again.init();
      await waitFor(() => again.isConnected);
    }, skip: skip);

    test('a restart does not fail the next request, whatever it is', () async {
      final app = await phone(liveness: const Duration(minutes: 1));
      await app.signIn(await ServerFinder.ask(at), 'correct horse');
      await Future<void>.delayed(const Duration(seconds: 4));
      await desk.hangUp();
      await desk.listen(at.port);
      await Future<void>.delayed(const Duration(milliseconds: 300));
      await app.api!.synthesizeAll('d1'); // a POST is never sent twice
      expect(desk.synthesizeAllBodies, hasLength(1));
    }, skip: skip);

    test('is found again at another address, and keeps the old one', () async {
      var port = at.port;
      final udp = await answering(() => port);
      final app = await phone(
        finder: () => ServerFinder(
          port: udp.port,
          targets: [InternetAddress.loopbackIPv4],
        ),
      );
      await app.signIn(await ServerFinder.ask(at), 'correct horse');
      await desk.hangUp();
      port = await desk.listen();
      await waitFor(() => app.desktop!.addresses.first.port == port);
      await waitFor(() => app.isConnected);
      expect(app.desktopStore.load()!.addresses, [
        ServerAddress('127.0.0.1', port),
        at,
      ]);
    }, skip: skip);

    test('another certificate at its address is refused', () async {
      final app = await phone();
      await app.signIn(await ServerFinder.ask(at), 'correct horse');
      await desk.hangUp();
      final other = TestCert.generate();
      final impostor = await FakeDesktop.start(other);
      addTearDown(() async {
        await impostor.stop();
        other.dispose();
      });
      await impostor.listen(at.port);
      await waitFor(() => app.status == ConnStatus.searching);
      await Future<void>.delayed(const Duration(milliseconds: 1500));
      expect(app.isConnected, isFalse);
      expect(impostor.paths, isEmpty);
    }, skip: skip);

    test('changing servers tells the old one, once it worked', () async {
      final app = await phone();
      await app.signIn(await ServerFinder.ask(at), 'correct horse');
      final otherCert = TestCert.generate();
      final other = await FakeDesktop.start(otherCert);
      addTearDown(() async {
        await other.stop();
        otherCert.dispose();
      });
      other
        ..desktopId = 'desk-2'
        ..password = 'other password';
      final otherAt = ServerAddress('127.0.0.1', await other.listen());
      final info = await ServerFinder.ask(otherAt);
      const told = 'DELETE /phone/v1/device';

      await expectLater(app.signIn(info, 'no'), throwsA(isA<ApiException>()));
      expect(app.desktop!.id, 'desk-1');
      await waitFor(() => app.isConnected); // back with the first
      expect(desk.paths, isNot(contains(told)));

      await app.signIn(info, 'other password');
      expect(app.desktop!.id, 'desk-2');
      expect(app.desktop!.addresses, [otherAt]);
      await waitFor(() => desk.paths.contains(told));
      // Its secret stays between the two of them.
      expect(other.pairBody, isNot(contains('replaces')));

      await app.signIn(info, 'other password');
      expect(other.pairBody!['replaces'], 'dev1.sekret');
    }, skip: skip);
  });
}
