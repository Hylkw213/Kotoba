/// Playback speed range shared with the web player and the api
/// (`DocumentSettingsUpdate.speed`): 0.5-3.5x in 0.05 steps.
const double speedMin = 0.5;
const double speedMax = 3.5;
const double speedStep = 0.05;

/// Number of slider divisions between [speedMin] and [speedMax].
const int speedDivisions = 60;

/// Quick-pick chips next to the slider.
const List<double> speedPresets = [1.0, 1.25, 1.5, 2.0];

/// Clamps to the range and snaps to the nearest 0.05.
double snapSpeed(double v) {
  final c = v.clamp(speedMin, speedMax).toDouble();
  return (c * 20).round() / 20;
}

/// "1.0×", "1.25×", "1.05×": two decimals, one trailing zero dropped.
String speedMultiplierText(double s) {
  final t = ((s * 100).round() / 100).toStringAsFixed(2);
  return '${t.endsWith('0') ? t.substring(0, t.length - 1) : t}×';
}
