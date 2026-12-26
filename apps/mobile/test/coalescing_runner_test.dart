import 'dart:async';

import 'package:flutter_test/flutter_test.dart';
import 'package:kotoba_companion/logic/coalescing_runner.dart';

void main() {
  test('a run during a pass makes it go round once more', () async {
    var passes = 0;
    final gate = Completer<void>();
    final r = CoalescingRunner(() async {
      passes++;
      if (passes == 1) await gate.future;
      return true;
    });
    final first = r.run();
    final second = r.run();
    final third = r.run();
    expect(identical(first, second) && identical(second, third), isTrue);
    gate.complete();
    await first;
    expect(passes, 2);
    expect(r.isRunning, isFalse);
  });

  test('a pass that stops at once leaves the runner free', () async {
    var passes = 0;
    final r = CoalescingRunner(() async {
      passes++;
      return false;
    });
    await r.run();
    await r.run();
    expect(passes, 2);
  });
}
