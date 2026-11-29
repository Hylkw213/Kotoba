import 'dart:async';

import 'package:flutter/foundation.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:kotoba_companion/connect/connect_service.dart';
import 'package:kotoba_companion/connect/sse_parser.dart';
import 'package:kotoba_companion/protocol/kotoba_api.dart';
import 'package:kotoba_companion/protocol/reverse_pool.dart';

import 'connect_test.dart' show FakePlayer;

/// Delegates the remote stream to a real [KotobaApi] over a pool that never
/// receives a socket from the desktop (a dropped link).
class _DeadLinkApi extends KotobaApi {
  _DeadLinkApi(this.real);
  final KotobaApi real;
  @override
  Stream<SseEvent> remoteEvents({
    Duration idle = const Duration(seconds: 45),
    void Function(String comment)? onComment,
    void Function()? onOpen,
    String? deviceName,
  }) => real.remoteEvents(idle: idle, onComment: onComment, onOpen: onOpen);
}

void main() {
  test('stopping the service while the desktop link is down does not '
      'leak a SocketException', () async {
    final uncaught = <Object>[];
    await runZonedGuarded(() async {
      final pool = ReversePool(
        fingerprint: '0' * 64,
        ports: const [0],
        takeTimeout: const Duration(milliseconds: 150),
      );
      final real = KotobaApi(pool: pool);
      final api = _DeadLinkApi(real);
      var online = true;
      final flag = ValueNotifier<int>(0);
      final svc = ConnectService(
        api: () => online ? api : null,
        isConnected: () => online,
        connectionChanges: flag,
        player: FakePlayer((_) async => throw StateError('unused')),
        delay: (d) async =>
            await Future<void>.delayed(const Duration(milliseconds: 10)),
      );
      svc.start();
      await Future<void>.delayed(const Duration(milliseconds: 40));
      // The link drops: the app is no longer connected mid-connect.
      online = false;
      flag.value++;
      // Let the pool's take timeout fire and any stray failure surface.
      await Future<void>.delayed(const Duration(milliseconds: 500));
      svc.dispose();
      real.close();
    }, (e, s) => uncaught.add(e));
    expect(uncaught, isEmpty);
  });
}
