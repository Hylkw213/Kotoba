import 'dart:async';
import 'dart:io';

import 'package:flutter_test/flutter_test.dart';
import 'package:kotoba_companion/protocol/kotoba_api.dart';
import 'package:kotoba_companion/protocol/reverse_pool.dart';

/// A pool whose [take] fails only AFTER the caller's own timeout fired, like
/// a desktop bridge that was killed with requests in flight.
class _LatePool extends ReversePool {
  _LatePool() : super(fingerprint: '0' * 64, ports: const [0]);
  int takes = 0;

  @override
  Future<SecureSocket> take({
    Duration timeout = const Duration(seconds: 10),
    bool first = false,
    Completer<SecureSocket>? waiter,
  }) {
    takes++;
    return Future<SecureSocket>.delayed(
      const Duration(milliseconds: 300),
      () => throw const SocketException(
        'No connection from the desktop within 10s',
      ),
    );
  }
}

void main() {
  test('a request abandoned by its timeout leaves no uncaught error', () async {
    final uncaught = <Object>[];
    final pool = _LatePool();
    await runZonedGuarded(() async {
      final api = KotobaApi(pool: pool);
      await expectLater(
        api.hello(timeout: const Duration(milliseconds: 100)),
        throwsA(isA<TimeoutException>()),
      );
      // Let the abandoned attempt fail (and, unfixed, retry and fail again).
      await Future<void>.delayed(const Duration(seconds: 2));
      api.close();
    }, (e, s) => uncaught.add(e));
    expect(uncaught, isEmpty);
    // The abandoned attempt must not go on retrying on fresh sockets.
    expect(pool.takes, 1);
  });
}
