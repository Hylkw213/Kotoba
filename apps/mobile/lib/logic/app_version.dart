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

/// Below zero when [a] is older than [b]; null when either isn't a plain
/// version.
int? compareVersions(String? a, String? b) {
  final x = parseVersion(a), y = parseVersion(b);
  if (x == null || y == null) return null;
  for (var i = 0; i < 3; i++) {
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
