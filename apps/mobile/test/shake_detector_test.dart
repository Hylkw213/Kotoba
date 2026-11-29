import 'package:flutter_test/flutter_test.dart';
import 'package:kotoba_companion/player/logic/shake_detector.dart';

/// One recorded accelerometer sample: x, y, z in m/s^2, time in ms.
class Sample {
  const Sample(this.x, this.y, this.z, this.tMs);
  final double x;
  final double y;
  final double z;
  final int tMs;
}

/// A still phone: magnitude ~ g.
Sample still(int tMs) => Sample(0.1, -0.1, 9.8, tMs);

/// A hard jolt: magnitude ~ 35 m/s^2 (~3.5 g).
Sample jolt(int tMs) => Sample(35.0, 1.0, 2.0, tMs);

List<bool> feed(ShakeDetector d, List<Sample> samples) {
  final out = <bool>[];
  for (final s in samples) {
    out.add(d.addSample(s.x, s.y, s.z, s.tMs));
  }
  return out;
}

void main() {
  test('a still phone never shakes', () {
    final d = ShakeDetector();
    final out = feed(d, [for (var t = 0; t <= 1000; t += 100) still(t)]);
    expect(out, everyElement(isFalse));
  });

  test('a single jolt is not a shake', () {
    final d = ShakeDetector();
    final out = feed(d, [still(0), jolt(500), still(1000)]);
    expect(out, everyElement(isFalse));
  });

  test('two jolts 300 ms apart is a shake', () {
    final d = ShakeDetector();
    final out = feed(d, [
      still(0),
      jolt(500),
      still(650),
      jolt(800),
      still(1000),
    ]);
    expect(out, [false, false, false, true, false]);
  });

  test('consecutive samples of one swing are one jolt, not a shake', () {
    final d = ShakeDetector();
    final out = feed(d, [jolt(100), jolt(110), jolt(120), still(200)]);
    expect(out, everyElement(isFalse));
  });

  test('a swing followed by a second one 150 ms later is a shake', () {
    final d = ShakeDetector();
    final out = feed(d, [jolt(100), jolt(110), still(130), jolt(250)]);
    expect(out, [false, false, false, true]);
  });

  test('two jolts 900 ms apart is not a shake', () {
    final d = ShakeDetector();
    final out = feed(d, [still(0), jolt(500), jolt(1400), still(2000)]);
    expect(out, everyElement(isFalse));
  });

  test('a long shake fires once within cooldown, then again after', () {
    final d = ShakeDetector();
    final out = feed(d, [
      jolt(100), // first jolt
      jolt(300), // fires (200 ms later); cooldown until 1300
      jolt(500), // cooldown: ignored
      jolt(700), // cooldown: ignored
      jolt(900), // cooldown: ignored
      jolt(1100), // cooldown: ignored
      still(1200),
      jolt(1400), // cooldown over: first jolt of the next pair
      jolt(1600), // fires again
    ]);
    expect(out, [false, true, false, false, false, false, false, false, true]);
  });
}
