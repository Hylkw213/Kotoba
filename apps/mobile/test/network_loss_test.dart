import 'dart:async';

import 'package:flutter_test/flutter_test.dart';
import 'package:kotoba_companion/platform.dart';
import 'package:kotoba_companion/protocol/models.dart';
import 'package:kotoba_companion/state/app_state.dart';
import 'package:kotoba_companion/storage/stores.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'support/tls_server.dart';

class FakeNetwork implements NetworkWatcher {
  final _c = StreamController<bool>.broadcast(sync: true);
  bool up = true;
  @override
  Future<bool> current() async => up;
  @override
  Stream<bool> get changes => _c.stream;
  void set(bool v) {
    up = v;
    _c.add(v);
  }
}

Future<void> waitFor(
  bool Function() cond, {
  Duration timeout = const Duration(seconds: 8),
}) async {
  final end = DateTime.now().add(timeout);
  while (!cond()) {
    if (DateTime.now().isAfter(end)) fail('condition not met within $timeout');
    await Future<void>.delayed(const Duration(milliseconds: 25));
  }
}

void main() {
  final hasSsl = opensslAvailable;
  late TestCert cert;
  late FakeDesktop desk;
  late AppState app;
  late FakeNetwork net;

  setUp(() async {
    if (!hasSsl) return;
    SharedPreferences.setMockInitialValues({});
    final prefs = await SharedPreferences.getInstance();
    cert = TestCert.generate();
    desk = await FakeDesktop.start(cert);
    net = FakeNetwork();
    final creds = MemoryCredentialStore();
    app = AppState(
      desktopStore: DesktopStore(prefs),
      credentialStore: creds,
      ports: const [0],
      helloRetry: const Duration(milliseconds: 100),
      lostGrace: const Duration(seconds: 30),
      network: net,
      livenessInterval: const Duration(milliseconds: 200),
      livenessTimeout: const Duration(milliseconds: 400),
    );
    app.desktop = DesktopRecord(
      id: 'desk-1',
      name: 'Test Desktop',
      fp: cert.fingerprint,
    );
    app.credentials = const Credentials('dev1', 'sekret');
    await creds.save(app.credentials!);
    await app.desktopStore.save(app.desktop!);
    await app.init();
    await waitFor(() => app.listenPort != null);
    await desk.keepDialing(app.listenPort!, n: 2);
    await waitFor(() => app.isConnected);
  });
  tearDown(() async {
    if (!hasSsl) return;
    await desk.stop();
    app.dispose();
    cert.dispose();
  });

  test(
    'losing Wi-Fi flips to searching at once; it returning reconnects',
    () async {
      net.set(false);
      expect(app.status, ConnStatus.searching);
      expect(app.isConnected, isFalse);
      expect(app.networkUp, isFalse);

      net.set(true);
      await desk.keepDialing(app.listenPort!, n: 2);
      await waitFor(() => app.isConnected);
    },
    skip: hasSsl ? false : opensslSkip,
  );

  test(
    'a request out of time is only a lost desktop when a hello fails too',
    () async {
      app.setForeground(true);
      final release = app.holdListening();
      addTearDown(release);
      app.setForeground(false); // no ping by itself there
      app.noteSlowRequest(TimeoutException('busy'));
      await Future<void>.delayed(const Duration(milliseconds: 500));
      expect(app.isConnected, isTrue);
      desk.helloHang = true;
      app.noteSlowRequest(TimeoutException('gone'));
      await waitFor(
        () => app.status == ConnStatus.searching,
        timeout: const Duration(seconds: 5),
      );
    },
    skip: hasSsl ? false : opensslSkip,
  );

  test(
    'a link that went silent is noticed by the liveness ping within seconds',
    () async {
      desk.helloHang = true;
      await waitFor(
        () => app.status == ConnStatus.searching,
        timeout: const Duration(seconds: 3),
      );
    },
    skip: hasSsl ? false : opensslSkip,
  );

  test(
    'a missed "network up" event is healed by the hello timer polling',
    () async {
      net.set(false);
      expect(app.networkUp, isFalse);
      // The platform never reports true; only current() changes.
      net.up = true;
      await desk.keepDialing(app.listenPort!, n: 2);
      await waitFor(() => app.isConnected);
      expect(app.networkUp, isTrue);
    },
    skip: hasSsl ? false : opensslSkip,
  );

  test(
    'a missed "network up" event is healed when the app returns to foreground',
    () async {
      net.set(false);
      app.setForeground(false);
      await Future<void>.delayed(const Duration(milliseconds: 50));
      net.up = true; // block lifted, no event delivered
      app.setForeground(true);
      await waitFor(() => app.networkUp);
      await waitFor(() => app.listenPort != null);
      await desk.keepDialing(app.listenPort!, n: 2);
      await waitFor(() => app.isConnected);
    },
    skip: hasSsl ? false : opensslSkip,
  );
}
