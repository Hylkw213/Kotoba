import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'package:crypto/crypto.dart';
import 'package:flutter/widgets.dart' hide KeepAlive;
import 'package:path_provider/path_provider.dart';
import 'package:shared_preferences/shared_preferences.dart';

import '../app_info.dart';
import '../logic/app_version.dart';
import '../platform.dart';

/// GitHub's answer at [url]: the HTTP status and the body.
typedef UpdateFetch = Future<(int, String)> Function(Uri url);

/// The bytes at [url]; throws when they can't be had.
typedef UpdateDownload = Stream<List<int>> Function(Uri url);

/// A release's APK as GitHub lists it. [sha256] is null when it gives none.
typedef UpdateApk = ({String version, int size, String? sha256});

/// "Check for updates" (ADR 0039), as on the desktop. The phone otherwise
/// talks to the paired computer only, so nothing here runs by itself unless
/// the user turned the weekly check on (off by default); the button checks
/// once.
///
/// One anonymous GET to GitHub for this repository's latest release: the
/// User-Agent says "Kotoba" and nothing else. With [testBuilds] on, a second
/// one for the list of releases, which has the test builds (ADR 0060). Nothing is downloaded until the
/// user asks for it with [install] (ADR 0059): that gets the release's APK and
/// hands it to Android, which asks before it installs, and only takes one
/// signed with the same key as this app.
class UpdateChecker extends ChangeNotifier with WidgetsBindingObserver {
  UpdateChecker({
    required this._prefs,
    this.currentVersion = appVersion,
    this._fetch = fetchFromGitHub,
    this._now = DateTime.now,
    this._download = downloadUpdate,
    this._cache = getTemporaryDirectory,
    this._openInstaller = installApk,
    KeepAlive? keepAlive,
  }) : _keepAlive = keepAlive ?? NoopKeepAlive();

  static const _repo = 'Hylkw213/Kotoba';

  /// GitHub leaves drafts and pre-releases (the test builds) out of this one.
  static final latestUrl = Uri.parse(
    'https://api.github.com/repos/$_repo/releases/latest',
  );

  /// The newest releases of any kind, for the test builds.
  static final listUrl = Uri.parse(
    'https://api.github.com/repos/$_repo/releases?per_page=30',
  );

  static const day = Duration(days: 1);
  static const week = Duration(days: 7);

  /// How often the open app looks whether a week (or day) has passed (no network), and
  /// so also how soon a check that found no connection is tried again.
  static const tickEvery = Duration(hours: 6);

  /// Out of the way of startup.
  static const firstTick = Duration(seconds: 30);
  static const timeout = Duration(seconds: 15);

  /// A download that brings nothing for this long has failed.
  static const stall = Duration(seconds: 30);

  static const offline =
      "Couldn't reach GitHub. Check your internet connection and try again.";
  static const downloadFailed =
      "The download didn't finish. Check your internet connection and try again.";
  static const noSpace =
      "The download couldn't be saved. Is there enough free space?";
  static const noInstaller =
      "Couldn't open Android's installer. Get the update from the release page.";
  static const gone = 'That version is no longer on GitHub.';
  static const busy =
      "GitHub isn't answering properly right now. Try again later.";

  final SharedPreferences _prefs;
  final String currentVersion;
  final UpdateFetch _fetch;
  final DateTime Function() _now;
  final UpdateDownload _download;
  final Future<Directory> Function() _cache;
  final Future<bool> Function(String path) _openInstaller;
  final KeepAlive _keepAlive;

  static const _weeklyKey = 'updates.weekly';
  static const _testBuildsKey = 'updates.test_builds';
  static const _checkedKey = 'updates.checked_at';
  static const _latestKey = 'updates.latest';
  static const _seenKey = 'updates.seen';

  Timer? _timer;
  bool _running = false;
  bool _observing = false;
  bool _disposed = false;
  DateTime? _failedAt;
  Future<void>? _inFlight;
  Future<void>? _installing;
  UpdateApk? _apk; // of the last check
  ({int received, int total})? _progress;

  bool get weekly => _prefs.getBool(_weeklyKey) ?? false;

  /// Test builds are offered too, and the weekly check is a daily one: they
  /// come out every night. Off by default.
  bool get testBuilds => _prefs.getBool(_testBuildsKey) ?? false;
  bool get checking => _inFlight != null;

  /// From the tap on the update until Android's installer opens.
  bool get installing => _installing != null;

  /// How far the download is, in bytes; null when there is none.
  ({int received, int total})? get progress => _progress;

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

  /// The release's page. Built here, not taken from GitHub's answer.
  static String releaseUrl(String version) =>
      'https://github.com/$_repo/releases/tag/${releaseTag(version)}';

  /// As .github/workflows/package.yml names the file.
  static String apkName(String version) => 'Kotoba-$version.apk';

  static Uri apkUrl(String version) => Uri.parse(
    'https://github.com/$_repo/releases/download/${releaseTag(version)}/${apkName(version)}',
  );

  /// Checks now. Two calls share one request. Throws [UpdateCheckFailed].
  Future<void> check() => _inFlight ??= _request().whenComplete(() {
    _inFlight = null;
    _notify();
  });

  Future<void> _request() async {
    scheduleMicrotask(_notify); // "Checking…"
    final json = await _ask(latestUrl);
    if (json is! Map || json['tag_name'] is! String) {
      throw const UpdateCheckFailed(busy);
    }
    final tag = json['tag_name'] as String;
    final usable =
        json['draft'] != true &&
        json['prerelease'] != true &&
        RegExp(r'^v\d').hasMatch(tag) &&
        parseVersion(tag) != null;
    // A release without an APK is no update for the phone.
    var apk = usable ? _apkIn(json['assets'], tag.substring(1)) : null;
    if (testBuilds) {
      final list = await _ask(listUrl);
      if (list is! List) throw const UpdateCheckFailed(busy);
      final test = _newestTest(list);
      // Turned off meanwhile: no test build after all.
      if (test != null &&
          testBuilds &&
          (apk == null || isNewerVersion(test.version, apk.version))) {
        apk = test;
      }
    }
    _apk = apk;
    await _prefs.setInt(_checkedKey, _now().millisecondsSinceEpoch);
    if (apk != null) {
      await _prefs.setString(_latestKey, apk.version);
    } else {
      await _prefs.remove(_latestKey);
    }
  }

  /// GitHub's JSON at [url]; null when it isn't any.
  Future<Object?> _ask(Uri url) async {
    final int status;
    final String body;
    try {
      (status, body) = await _fetch(url).timeout(timeout);
    } catch (_) {
      throw const UpdateCheckFailed(offline);
    }
    try {
      return status == 200 ? jsonDecode(body) : null;
    } on FormatException {
      return null; // Not GitHub (a hotel's sign-in page, say).
    }
  }

  /// The newest test build with an APK: some have none (ADR 0060).
  static UpdateApk? _newestTest(List<Object?> releases) {
    UpdateApk? newest;
    for (final r in releases) {
      if (r is! Map || r['draft'] == true || r['prerelease'] != true) continue;
      final tag = r['tag_name'];
      if (tag is! String || !tag.startsWith('test-')) continue;
      final version = tag.substring(5);
      if (!isTestVersion(version)) continue;
      final apk = _apkIn(r['assets'], version);
      if (apk == null) continue;
      if (newest == null || isNewerVersion(version, newest.version)) {
        newest = apk;
      }
    }
    return newest;
  }

  static UpdateApk? _apkIn(Object? assets, String version) {
    if (assets is! List) return null;
    for (final a in assets) {
      if (a is! Map || a['name'] != apkName(version)) continue;
      final size = a['size'];
      if (size is! int || size <= 0) continue;
      final digest = a['digest'];
      return (
        version: version,
        size: size,
        sha256: digest is String && digest.startsWith('sha256:')
            ? digest.substring(7).toLowerCase()
            : null,
      );
    }
    return null;
  }

  /// Downloads the newest version and opens Android's installer with it. Two
  /// calls share one download. Throws [UpdateCheckFailed].
  Future<void> install() => _installing ??= _install().whenComplete(() {
    _installing = null;
    _progress = null;
    _notify();
  });

  Future<void> _install() async {
    // What was found may be from days ago: ask again what is newest.
    await check();
    final apk = _apk;
    if (apk == null || available == null) throw const UpdateCheckFailed(gone);
    final File file;
    try {
      file = await _get(apk);
    } on UpdateCheckFailed {
      rethrow;
    } on FileSystemException {
      throw const UpdateCheckFailed(noSpace);
    } catch (_) {
      throw const UpdateCheckFailed(downloadFailed);
    }
    // Android ignores, without a word, what an app behind another one opens.
    await _onScreen();
    if (!await _openInstaller(file.path)) {
      throw const UpdateCheckFailed(noInstaller);
    }
  }

  static Future<void> _onScreen() async {
    final state = WidgetsBinding.instance.lifecycleState;
    if (state == null || state == AppLifecycleState.resumed) return;
    final back = Completer<void>();
    final listener = AppLifecycleListener(
      onResume: () {
        if (!back.isCompleted) back.complete();
      },
    );
    await back.future;
    listener.dispose();
  }

  /// The APK on disk, complete and checked. One from before (the user said no
  /// to Android's question) is used again.
  Future<File> _get(UpdateApk apk) async {
    final dir = await _dir();
    final file = File('${dir.path}/${apkName(apk.version)}');
    if (await file.exists() && await _intact(file, apk)) return file;
    await _clear();
    await dir.create(recursive: true);
    final part = File('${file.path}.part');
    // Android soon stops an app that works on behind another one.
    unawaited(_keepAlive.begin('Downloading Kotoba ${apk.version}'));
    try {
      await _fetchTo(part, apk);
      if (!await _intact(part, apk)) {
        throw const UpdateCheckFailed(downloadFailed);
      }
      return await part.rename(file.path);
    } catch (_) {
      await _clear(); // don't leave half a file on a full phone
      rethrow;
    } finally {
      unawaited(_keepAlive.end());
    }
  }

  Future<void> _fetchTo(File part, UpdateApk apk) async {
    final out = await part.open(mode: FileMode.write);
    var received = 0, shown = 0;
    try {
      _progress = (received: 0, total: apk.size);
      _notify();
      await for (final bytes in _download(apkUrl(apk.version)).timeout(stall)) {
        received += bytes.length;
        if (received > apk.size) throw const UpdateCheckFailed(downloadFailed);
        await out.writeFrom(bytes);
        // A hundred steps are enough for the bar.
        if (received - shown < apk.size / 100) continue;
        shown = received;
        _progress = (received: received, total: apk.size);
        _notify();
      }
    } finally {
      await out.close();
    }
  }

  Future<bool> _intact(File f, UpdateApk apk) async =>
      await f.length() == apk.size &&
      (apk.sha256 == null ||
          '${await sha256.bind(f.openRead()).first}' == apk.sha256);

  /// The only folder Android's installer can read from (UpdateProvider.kt).
  Future<Directory> _dir() async =>
      Directory('${(await _cache()).path}/kotoba_update');

  Future<void> _clear() async {
    try {
      await (await _dir()).delete(recursive: true);
    } catch (_) {
      // Not there.
    }
  }

  Future<void> setWeekly(bool on) async {
    await _prefs.setBool(_weeklyKey, on);
    _failedAt = null;
    _schedule(Duration.zero);
    _notify();
  }

  /// Off only stops offering test builds: an installed one stays.
  Future<void> setTestBuilds(bool on) async {
    await _prefs.setBool(_testBuildsKey, on);
    if (!on && isTestVersion(_prefs.getString(_latestKey))) {
      _apk = null;
      await _prefs.remove(_latestKey);
    }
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
    // Installed meanwhile: its file can go.
    if (available == null && !installing) unawaited(_clear());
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

  bool get _due {
    final now = _now();
    final failed = _failedAt;
    if (failed != null &&
        !failed.isAfter(now) &&
        now.difference(failed) < tickEvery) {
      return false;
    }
    final at = checkedAt;
    // A time in the future means the clock was wrong then.
    return at == null ||
        at.isAfter(now) ||
        now.difference(at) >= (testBuilds ? day : week);
  }

  Future<void> _tick() async {
    if (_due) {
      try {
        await check();
        _failedAt = null;
      } on UpdateCheckFailed {
        _failedAt = _now(); // No connection: quietly try again later.
      }
    }
    _schedule(tickEvery);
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
UpdateChecker? updateCheckerFor(
  SharedPreferences prefs,
  bool? fromPlay, {
  KeepAlive? keepAlive,
}) {
  const key = 'updates.from_play';
  if (fromPlay != null) unawaited(prefs.setBool(key, fromPlay));
  return fromPlay ?? prefs.getBool(key) ?? false
      ? null
      : UpdateChecker(prefs: prefs, keepAlive: keepAlive);
}

/// Why a check gave no answer, in words for the user.
class UpdateCheckFailed implements Exception {
  const UpdateCheckFailed(this.message);
  final String message;
  @override
  String toString() => message;
}

Future<(int, String)> fetchFromGitHub(Uri url) async {
  final client = HttpClient()
    ..userAgent = 'Kotoba'
    ..connectionTimeout = UpdateChecker.timeout;
  try {
    final req = await client.getUrl(url);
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

Stream<List<int>> downloadUpdate(Uri url) async* {
  final client = HttpClient()
    ..userAgent = 'Kotoba'
    ..connectionTimeout = UpdateChecker.timeout;
  try {
    // Its own timeout, shorter than [UpdateChecker.stall]: a stream can't be
    // cancelled before its first bytes.
    final res = await client
        .getUrl(url)
        .then((req) => req.close())
        .timeout(UpdateChecker.timeout);
    if (res.statusCode != 200) throw HttpException('${res.statusCode}');
    yield* res;
  } finally {
    client.close(force: true);
  }
}
