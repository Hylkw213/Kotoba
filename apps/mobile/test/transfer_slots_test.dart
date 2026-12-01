import 'package:flutter_test/flutter_test.dart';
import 'package:kotoba_companion/logic/download_text.dart';
import 'package:kotoba_companion/state/transfer_slots.dart';

void main() {
  test('the first max get a slot, the rest wait in line, in order', () async {
    final s = TransferSlots(max: 2);
    final started = <String>[];
    for (final b in ['a', 'b', 'c', 'd']) {
      s.acquire(b).then((_) => started.add(b));
    }
    await Future<void>.delayed(Duration.zero);
    expect(started, ['a', 'b']);
    expect(s.placeInLine('c'), 1);
    expect(s.placeInLine('d'), 2);

    s.release('a');
    await Future<void>.delayed(Duration.zero);
    expect(started, ['a', 'b', 'c']);
    expect(s.holds('c'), true);
    expect(s.placeInLine('d'), 1);
  });

  test('leaving the line wakes the waiter without a slot', () async {
    final s = TransferSlots(max: 1);
    await s.acquire('a');
    var woke = false;
    s.acquire('b').then((_) => woke = true);
    s.release('b');
    await Future<void>.delayed(Duration.zero);
    expect(woke, true);
    expect(s.holds('b'), false);
    expect(s.queued, 0);
  });

  test('acquire is idempotent; releasing a stranger is harmless', () async {
    final s = TransferSlots(max: 1);
    await s.acquire('a');
    await s.acquire('a');
    expect(s.active, 1);
    s.release('nobody');
    expect(s.holds('a'), true);
  });

  test('queued text', () {
    expect(queuedText(1, 4), 'Queued · next up · 4 books download at a time');
    expect(
      queuedText(3, 4),
      'Queued · 3rd in line · 4 books download at a time',
    );
    expect(queuedText(null, 4), 'Queued · 4 books download at a time');
    expect([1, 2, 3, 4, 11, 12, 13, 21, 22, 23, 101].map(ordinal).toList(), [
      '1st',
      '2nd',
      '3rd',
      '4th',
      '11th',
      '12th',
      '13th',
      '21st',
      '22nd',
      '23rd',
      '101st',
    ]);
  });
}
