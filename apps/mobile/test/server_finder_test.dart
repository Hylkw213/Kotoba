// Finding an always-on server on the network, over real TLS sockets (#166).
import 'dart:async';
import 'dart:io';

import 'package:flutter_test/flutter_test.dart';
import 'package:kotoba_companion/protocol/server_finder.dart';
import 'package:kotoba_companion/state/app_state.dart';
import 'package:kotoba_companion/storage/stores.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'support/tls_server.dart';

void main() {
  group('finding servers', () {
    final skip = opensslAvailable ? false : opensslSkip;
    late TestCert cert;
    late FakeDesktop desk;
    late ServerFinder finder;

    setUp(() async {
      if (!opensslAvailable) return;
      cert = TestCert.generate();
      desk = await FakeDesktop.start(cert);
      finder = ServerFinder(ports: const [0]);
      await finder.start();
    });
    tearDown(() async {
      if (!opensslAvailable) return;
      await finder.close();
      await desk.stop();
      cert.dispose();
    });

    test('a server that offers itself, pinned to its certificate', () async {
      desk.offerCode = 'c1';
      final news = finder.changes.first;
      await desk.dial(finder.port!);
      await news.timeout(const Duration(seconds: 5));
      final s = finder.servers.single;
      expect((s.name, s.id, s.code), ('Shelf', 'desk-1', 'c1'));
      expect(s.fp, cert.fingerprint);

      // The same one again is no second entry.
      await desk.dial(finder.port!);
      await Future<void>.delayed(const Duration(milliseconds: 200));
      expect(finder.servers, hasLength(1));
    }, skip: skip);

    test('not the desktop app, a stranger, or a silent caller', () async {
      await desk.dial(finder.port!); // no offer
      (await Socket.connect('127.0.0.1', finder.port!)).write('hello\n');
      await Socket.connect('127.0.0.1', finder.port!);
      await Future<void>.delayed(const Duration(milliseconds: 300));
      expect(finder.servers, isEmpty);
      // It still answers after that.
      desk.offerCode = 'c1';
      await desk.dial(finder.port!);
      await Future<void>.delayed(const Duration(milliseconds: 300));
      expect(finder.servers, hasLength(1));
    }, skip: skip);

    test('a name is shown on one line, and not endlessly', () async {
      desk
        ..offerCode = 'c1'
        ..offerName = 'My\n\nshelf ${'x' * 300}';
      await desk.dial(finder.port!);
      await Future<void>.delayed(const Duration(milliseconds: 300));
      expect(finder.servers.single.name, startsWith('My shelf x'));
      expect(finder.servers.single.name.length, 60);
    }, skip: skip);

    test('stop frees the port for pairing', () async {
      final port = finder.port!;
      await finder.stop();
      await (await ServerSocket.bind(InternetAddress.anyIPv4, port)).close();
    }, skip: skip);

    test('found, tapped, paired; forgetting tells the server', () async {
      SharedPreferences.setMockInitialValues({});
      desk.offerCode = 'c1';
      await desk.dial(finder.port!);
      await Future<void>.delayed(const Duration(milliseconds: 300));
      final server = finder.servers.single;
      await finder.stop();

      final app = AppState(
        desktopStore: DesktopStore(await SharedPreferences.getInstance()),
        credentialStore: MemoryCredentialStore(),
        ports: const [0],
      );
      addTearDown(app.dispose);
      final pairing = app.pair(server);
      while (app.listenPort == null) {
        await Future<void>.delayed(const Duration(milliseconds: 10));
      }
      await desk.keepDialing(app.listenPort!, n: 2);
      await pairing;
      expect(app.isConnected, isTrue);
      expect(app.onServer, isTrue);

      await app.forget();
      expect(app.isPaired, isFalse);
      expect(desk.paths, contains('DELETE /phone/v1/device'));
    }, skip: skip);
  });
}
