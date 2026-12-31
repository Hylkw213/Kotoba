import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'package:flutter/widgets.dart';
import 'package:shared_preferences/shared_preferences.dart';

import '../app_info.dart';
import '../logic/app_version.dart';

/// GitHub's answer: the HTTP status and the body.
typedef UpdateFetch = Future<(int, String)> Function();

/// "Check for updates" (ADR 0039), as on the desktop. The phone otherwise
/// talks to the paired computer only, so nothing here runs by itself unless
/// the user turned the weekly check on (off by default); the button checks
/// once.
///
/// One anonymous GET to GitHub for this repository's latest release: the
/// User-Agent says "Kotoba" and nothing else. Nothing is downloaded or
/// installed: the user gets a link.
class UpdateChecker extends ChangeNotifier with WidgetsBindingObserver {
  UpdateChecker({
    required this._prefs,
    this.currentVersion = appVersion,
    this._fetch = fetchLatestRelease,
    this._now = DateTime.now,
  });

  static const _repo = 'Hylkw213/Kotoba';

  /// GitHub leaves drafts and pre-releases (the test builds) out of this one.
  static final latestUrl = Uri.parse(
    'https://api.github.com/repos/$_repo/releases/latest',
  );

  static const week = Duration(days: 7);

  /// How often the open app looks whether a week has passed (no network).
  static const tickEvery = Duration(hours: 6);

  /// How soon a weekly check that failed is tried again, twice as long each
  /// time up to [tickEvery], as on the desktop: a phone that was just picked
  /// up often has no connection yet, and the app is closed long before six
  /// hours.
  static const retryAfter = Duration(minutes: 2);

  /// A server of GitHub's that was out for a moment is asked once more.
  static const againAfter = Duration(seconds: 1);

  /// Out of the way of startup.
  static const firstTick = Duration(seconds: 30);
  static const timeout = Duration(seconds: 15);

  static const offline =
      "Couldn't reach GitHub. Check your internet connection and try again.";
  static const busy =
      "GitHub isn't answering properly right now. Try again later.";

  /// GitHub answers only so many anonymous questions an hour for one internet
  /// address, which a mobile network or a VPN shares.
  static const limited =
      'GitHub gets too many requests from your internet connection (mobile '
      'networks and VPNs share one with others). Try again in an hour.';

  final SharedPreferences _prefs;
  final String currentVersion;
  final UpdateFetch _fetch;
  final DateTime Function() _now;

  static const _weeklyKey = 'updates.weekly';
  static const _checkedKey = 'updates.checked_at';
  static const _latestKey = 'updates.latest';
  static const _seenKey = 'updates.seen';

  Timer? _timer;
  bool _running = false;
  bool _observing = false;
  bool _disposed = false;
  DateTime? _failedAt;
  int _failures = 0; // weekly checks in a row
  Future<void>? _inFlight;

  bool get weekly => _prefs.getBool(_weeklyKey) ?? false;
  bool get checking => _inFlight != null;

  DateTime? get checkedAt {
    final ms = _prefs.getInt(_checkedKey);
    return ms == null ? null : DateTime.fromMillisecondsSinceEpoch(ms);
  }

  /// A newer version, or null. Gone by itself once it is installed.
  String? get available {
    final v = _prefs.getString(_latestKey);
    return isNewerVersion(v, currentVersion) ? v : null;
  }

  /// There is a new version the user hasn't seen in Settings yet.
  bool get unseen =>
      available != null && _prefs.getString(_seenKey) != available;

  void markSeen() {
    if (!unseen) return;
    unawaited(_prefs.setString(_seenKey, available!));
    notifyListeners();
  }

  /// The download page. Built here, not taken from GitHub's answer.
  static String releaseUrl(String version) =>
      'https://github.com/$_repo/releases/tag/v$version';

  /// Checks now. Two calls share one request. Throws [UpdateCheckFailed].
  Future<void> check() => _inFlight ??= _request().whenComplete(() {
    _inFlight = null;
    _notify();
  });

  Future<void> _request() async {
    scheduleMicrotask(_notify); // "Checking…"
    int status;
    String body;
    try {
      (status, body) = await _fetch().timeout(timeout);
      if (status >= 500) {
        await Future<void>.delayed(againAfter);
        (status, body) = await _fetch().timeout(timeout);
      }
    } catch (_) {
      throw const UpdateCheckFailed(offline);
    }
    Object? json;
    try {
      if (status == 200) json = jsonDecode(body);
    } on FormatException {
      // Not GitHub (a hotel's sign-in page, say).
    }
    if (json is! Map || json['tag_name'] is! String) {
      throw UpdateCheckFailed(status == 403 || status == 429 ? limited : busy);
    }
    final tag = json['tag_name'] as String;
    final usable =
        json['draft'] != true &&
        json['prerelease'] != true &&
        RegExp(r'^v\d').hasMatch(tag) &&
        parseVersion(tag) != null;
    await _prefs.setInt(_checkedKey, _now().millisecondsSinceEpoch);
    if (usable) {
      await _prefs.setString(_latestKey, tag.substring(1));
    } else {
      await _prefs.remove(_latestKey);
    }
  }

  Future<void> setWeekly(bool on) async {
    await _prefs.setBool(_weeklyKey, on);
    _failedAt = null;
    _failures = 0;
    _schedule(Duration.zero);
    _notify();
  }

  /// Starts the weekly check, if it is on. It only runs while the app is on
  /// screen.
  void start() {
    _running = true;
    if (!_observing) {
      _observing = true;
      WidgetsBinding.instance.addObserver(this);
    }
    _schedule(firstTick);
  }

  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    if (state == AppLifecycleState.resumed) {
      _running = true;
      _schedule(firstTick);
    } else if (state == AppLifecycleState.paused ||
        state == AppLifecycleState.hidden) {
      _running = false;
      _timer?.cancel();
    }
  }

  void _schedule(Duration d) {
    _timer?.cancel();
    _timer = _running && weekly && !_disposed ? Timer(d, _tick) : null;
  }

  /// How long to leave GitHub alone after a check that failed.
  Duration get _pause {
    final failed = _failedAt;
    final now = _now();
    if (failed == null || failed.isAfter(now)) return Duration.zero;
    final wait = retryAfter * (1 << (_failures - 1).clamp(0, 10));
    final left = (wait < tickEvery ? wait : tickEvery) - now.difference(failed);
    return left.isNegative ? Duration.zero : left;
  }

  bool get _due {
    if (_pause > Duration.zero) return false;
    final now = _now();
    final at = checkedAt;
    // A time in the future means the clock was wrong then.
    return at == null || at.isAfter(now) || now.difference(at) >= week;
  }

  Future<void> _tick() async {
    if (_due) {
      try {
        await check();
        _failedAt = null;
        _failures = 0;
      } on UpdateCheckFailed {
        _failedAt = _now(); // No connection: quietly try again later.
        _failures++;
      }
    }
    final pause = _pause;
    _schedule(pause > Duration.zero ? pause : tickEvery);
  }

  void _notify() {
    if (!_disposed) notifyListeners();
  }

  @override
  void dispose() {
    _disposed = true;
    _timer?.cancel();
    if (_observing) WidgetsBinding.instance.removeObserver(this);
    super.dispose();
  }
}

/// The app's [UpdateChecker]; null when the Play Store installed the app: it
/// does the updating then, and Google doesn't want apps pointing elsewhere.
///
/// [fromPlay] is null when Android couldn't be asked this time; the last
/// answer counts then.
UpdateChecker? updateCheckerFor(SharedPreferences prefs, bool? fromPlay) {
  const key = 'updates.from_play';
  if (fromPlay != null) unawaited(prefs.setBool(key, fromPlay));
  return fromPlay ?? prefs.getBool(key) ?? false
      ? null
      : UpdateChecker(prefs: prefs);
}

/// Why a check gave no answer, in words for the user.
class UpdateCheckFailed implements Exception {
  const UpdateCheckFailed(this.message);
  final String message;
  @override
  String toString() => message;
}

Future<(int, String)> fetchLatestRelease() async {
  final client = HttpClient()
    ..userAgent = 'Kotoba'
    ..connectionTimeout = UpdateChecker.timeout;
  try {
    final req = await client.getUrl(UpdateChecker.latestUrl);
    req.headers.set(HttpHeaders.acceptHeader, 'application/vnd.github+json');
    final res = await req.close();
    return (
      res.statusCode,
      await utf8.decodeStream(res).timeout(UpdateChecker.timeout),
    );
  } finally {
    client.close(force: true);
  }
}
