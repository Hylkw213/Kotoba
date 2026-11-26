import 'dart:io';

import 'package:flutter_test/flutter_test.dart';
import 'package:kotoba_companion/protocol/models.dart';
import 'package:kotoba_companion/state/app_state.dart';
import 'package:kotoba_companion/storage/stores.dart';
import 'package:shared_preferences/shared_preferences.dart';

Future<void> waitFor(
  bool Function() cond, {
  Duration timeout = const Duration(seconds: 8),
}) async {
  final end = DateTime.now().add(timeout);
  while (!cond()) {
    if (DateTime.now().isAfter(end)) fail('condition not met within $timeout');
    await Future<void>.delayed(const Duration(milliseconds: 20));
  }
}

void main() {
  late AppState app;
  late ServerSocket blocker;

  Future<AppState> make(List<int> ports) async {
    SharedPreferences.setMockInitialValues({});
    final prefs = await SharedPreferences.getInstance();
    final creds = MemoryCredentialStore();
    await creds.save(const Credentials('dev', 'sek'));
    final ds = DesktopStore(prefs);
    await ds.save(const DesktopRecord(id: 'd', name: 'D', fp: 'ab'));
    final a = AppState(
      desktopStore: ds,
      credentialStore: creds,
      ports: ports,
      helloRetry: const Duration(milliseconds: 100),
      listenRetryMin: const Duration(milliseconds: 50),
      listenRetryMax: const Duration(milliseconds: 200),
    );
    return a;
  }

  setUp(() async {
    blocker = await ServerSocket.bind(InternetAddress.anyIPv4, 0);
  });
  tearDown(() async {
    app.dispose();
    await blocker.close();
  });

  test('a failed bind retries with doubling backoff, then listens', () async {
    app = await make([blocker.port]);
    await app.init();
    expect(app.isListening, isFalse);
    expect(app.listenError, isNotNull);
    expect(app.status, ConnStatus.searching);
    await waitFor(() => app.listenBackoff == const Duration(milliseconds: 200));
    expect(app.isListening, isFalse);
    await blocker.close(); // the port frees up
    await waitFor(() => app.isListening);
    expect(app.listenError, isNull);
    expect(app.listenBackoff, isNull);
  });

  test('a hold keeps the listener up in the background', () async {
    await blocker.close();
    app = await make([0]);
    await app.init();
    expect(app.isListening, isTrue);
    final release = app.holdListening();
    app.setForeground(false);
    await Future<void>.delayed(const Duration(milliseconds: 100));
    expect(app.isListening, isTrue);
    release();
    await waitFor(() => !app.isListening);
    app.setForeground(true);
    await waitFor(() => app.isListening);
  });
}
