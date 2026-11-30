import 'package:flutter_test/flutter_test.dart';
import 'package:kotoba_companion/player/logic/speed.dart';
import 'package:kotoba_companion/player/player_screen.dart'
    show sleepSemantics, speedSemantics;

void main() {
  test('speed and sleep chips have spoken labels', () {
    expect(speedSemantics(1.25), 'Playback speed, 1.25 times');
    expect(speedSemantics(1.0), 'Playback speed, 1 times');
    expect(speedSemantics(1.5), 'Playback speed, 1.5 times');
    expect(
      sleepSemantics(
        active: true,
        remaining: const Duration(minutes: 11, seconds: 5),
      ),
      'Sleep timer, 12 minutes left',
    );
    expect(
      sleepSemantics(active: true, remaining: const Duration(seconds: 40)),
      'Sleep timer, 1 minute left',
    );
    expect(sleepSemantics(active: false), 'Sleep timer, off');
  });

  test('range is 0.5-3.5 in 0.05 steps', () {
    expect(speedMin, 0.5);
    expect(speedMax, 3.5);
    expect((speedMax - speedMin) / speedStep, closeTo(speedDivisions, 1e-9));
  });

  test('snapSpeed clamps and rounds to 0.05', () {
    expect(snapSpeed(1.27), 1.25);
    expect(snapSpeed(1.0 + 0.05), 1.05);
    expect(snapSpeed(9), 3.5);
    expect(snapSpeed(0.1), 0.5);
  });

  test('speedMultiplierText trims one trailing zero', () {
    expect(speedMultiplierText(1.0), '1.0×');
    expect(speedMultiplierText(1.25), '1.25×');
    expect(speedMultiplierText(1.05), '1.05×');
    expect(speedMultiplierText(3.5), '3.5×');
  });
}
