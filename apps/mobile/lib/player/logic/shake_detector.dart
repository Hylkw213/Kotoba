// Shake detector. Pure Dart; the caller supplies the clock (sample times
// in ms) and feeds one accelerometer sample at a time.

import 'dart:math' show sqrt;

/// One accelerometer reading, m/s^2, gravity included.
class AccelSample {
  const AccelSample(this.x, this.y, this.z);
  final double x;
  final double y;
  final double z;
}

/// Detects a physical shake of the phone from raw accelerometer samples
/// (m/s^2, gravity included). A shake is at least [joltThresholdCount]
/// "jolts" within [joltWindowMs] of each other; after reporting a shake,
/// samples are ignored for [cooldownMs] so one shake fires exactly once.
class ShakeDetector {
  ShakeDetector();

  /// Gravity, m/s^2 -- a still phone reads ~this magnitude.
  static const double gravity = 9.81;

  /// A jolt is |magnitude - gravity| above this, in m/s^2.
  static const double joltDeviation = 2.5 * gravity;

  /// How many jolts make a shake.
  static const int joltThresholdCount = 2;

  /// Jolts must land this close together (ms) to count as one shake.
  static const int joltWindowMs = 600;

  /// Consecutive above-threshold samples from one swing (the sensor runs at
  /// ~100 Hz) are one jolt: a jolt counts only when at least this long (ms)
  /// after the previous one.
  static const int minJoltGapMs = 150;

  /// After reporting a shake, ignore samples this long (ms).
  static const int cooldownMs = 1000;

  /// Time (ms) of the first jolt of the current candidate pair.
  int? _firstJoltMs;

  /// Samples before this time (ms) are ignored (post-shake cooldown).
  int? _cooldownUntilMs;

  /// Feeds one accelerometer sample and returns true exactly once per
  /// shake: when at least [joltThresholdCount] jolts have landed within
  /// [joltWindowMs] of each other.
  bool addSample(double x, double y, double z, int tMs) {
    final cooldownUntil = _cooldownUntilMs;
    if (cooldownUntil != null && tMs < cooldownUntil) return false;
    final magnitude = sqrt(x * x + y * y + z * z);
    if ((magnitude - gravity).abs() <= joltDeviation) return false;
    final first = _firstJoltMs;
    // Still the same swing as the first jolt: not a second one.
    if (first != null && tMs - first < minJoltGapMs) return false;
    if (first == null || tMs - first > joltWindowMs) {
      // First jolt (or the gap was too long): start a new candidate pair.
      _firstJoltMs = tMs;
      return false;
    }
    _firstJoltMs = null;
    _cooldownUntilMs = tMs + cooldownMs;
    return true;
  }
}
