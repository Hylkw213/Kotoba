/// Kotoba's version numbers, compared the way the desktop does
/// (apps/desktop/src/updates.js). Pure Dart.
library;

/// `[major, minor, patch]`, or null for anything that isn't a plain version
/// ("test-1.1.0-dev.5", "v1.0.0-rc.1").
List<int>? parseVersion(String? text) {
  final m = RegExp(
    r'^v?(\d{1,9})\.(\d{1,9})\.(\d{1,9})$',
  ).firstMatch(text ?? '');
  return m == null ? null : [for (var i = 1; i <= 3; i++) int.parse(m[i]!)];
}

final _testVersion = RegExp(r'^(\d{1,9}\.\d{1,9}\.\d{1,9})-dev\.(\d{1,9})$');

/// "1.2.0-dev.13": a test build, on the way to 1.2.0.
bool isTestVersion(String? text) => _testVersion.hasMatch(text ?? '');

/// The tag a version is published under: test builds have their own (ADR 51).
String releaseTag(String version) =>
    isTestVersion(version) ? 'test-$version' : 'v$version';

/// As [parseVersion], with a test build's number behind it. A release comes
/// after all of its test builds.
List<int>? _parseAny(String? text) {
  final test = _testVersion.firstMatch(text ?? '');
  final plain = parseVersion(test == null ? text : test[1]);
  if (plain == null) return null;
  return [...plain, test == null ? 1000000000 : int.parse(test[2]!)];
}

/// Below zero when [a] is older than [b]; null when either is neither a
/// release's version nor a test build's.
int? compareVersions(String? a, String? b) {
  final x = _parseAny(a), y = _parseAny(b);
  if (x == null || y == null) return null;
  for (var i = 0; i < 4; i++) {
    if (x[i] != y[i]) return x[i].compareTo(y[i]);
  }
  return 0;
}

bool isNewerVersion(String? candidate, String? current) =>
    (compareVersions(candidate, current) ?? 0) > 0;

/// The newest desktop that doesn't tell the phone its version.
const lastSilentDesktop = '0.2.0';

/// The note in Settings when the phone and the paired computer run different
/// versions; null when they match or nothing is known. [desktop] is what the
/// computer said: null = never connected, '' = it doesn't say (an older one).
({String title, String text})? versionNote({
  required String phone,
  required String? desktop,
}) {
  if (desktop == null) return null;
  final order = compareVersions(
    desktop.isEmpty ? lastSilentDesktop : desktop,
    phone,
  );
  if (order == null || order == 0) return null;
  const advice = 'Some things may not work until both have the same version.';
  if (order > 0) {
    return (
      title: 'Kotoba on this phone is older',
      text: 'This phone has $phone, your computer has $desktop. $advice',
    );
  }
  return (
    title: 'Kotoba on your computer is older',
    text: desktop.isEmpty
        ? 'This phone has $phone. $advice'
        : 'Your computer has $desktop, this phone has $phone. $advice',
  );
}
