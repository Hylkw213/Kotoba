import 'package:flutter_test/flutter_test.dart';
import 'package:kotoba_companion/player/logic/speed.dart';

void main() {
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
