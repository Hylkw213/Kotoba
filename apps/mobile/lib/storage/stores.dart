import 'dart:convert';

import 'package:flutter_secure_storage/flutter_secure_storage.dart';
import 'package:shared_preferences/shared_preferences.dart';

import '../protocol/models.dart';

/// device_id / device_secret live in the Android keystore-backed store.
abstract class CredentialStore {
  Future<Credentials?> load();
  Future<void> save(Credentials c);
  Future<void> clear();
}

class SecureCredentialStore implements CredentialStore {
  SecureCredentialStore([FlutterSecureStorage? s])
    : _s = s ?? const FlutterSecureStorage();
  final FlutterSecureStorage _s;

  @override
  Future<Credentials?> load() async {
    final id = await _s.read(key: 'device_id');
    final secret = await _s.read(key: 'device_secret');
    return id == null || secret == null ? null : Credentials(id, secret);
  }

  @override
  Future<void> save(Credentials c) async {
    await _s.write(key: 'device_id', value: c.deviceId);
    await _s.write(key: 'device_secret', value: c.secret);
  }

  @override
  Future<void> clear() async {
    await _s.delete(key: 'device_id');
    await _s.delete(key: 'device_secret');
  }
}

class MemoryCredentialStore implements CredentialStore {
  Credentials? value;
  @override
  Future<Credentials?> load() async => value;
  @override
  Future<void> save(Credentials c) async => value = c;
  @override
  Future<void> clear() async => value = null;
}

/// The paired desktop (id, name, fp) as JSON.
class DesktopStore {
  DesktopStore(this._prefs);
  final SharedPreferences _prefs;
  static const _key = 'desktop_record';

  DesktopRecord? load() {
    final raw = _prefs.getString(_key);
    if (raw == null) return null;
    try {
      return DesktopRecord.fromJson(jsonDecode(raw) as Map<String, dynamic>);
    } catch (_) {
      return null;
    }
  }

  Future<void> save(DesktopRecord r) =>
      _prefs.setString(_key, jsonEncode(r.toJson()));

  /// Forgets the desktop, and what belongs to it alone: its cached library
  /// and setting changes not yet sent to it.
  Future<void> clear() async {
    await _prefs.remove(_key);
    await _prefs.remove(_pendingKey);
    await _prefs.remove(_libraryKey);
    await _prefs.remove(_versionKey);
    await _prefs.remove(_learningKey);
  }

  /// The desktop's version of Kotoba when it was last in reach: null = not
  /// known yet, '' = it doesn't say (0.2.0 or older).
  static const _versionKey = 'desktop_version';
  String? get desktopVersion => _prefs.getString(_versionKey);
  Future<void> saveDesktopVersion(String v) => _prefs.setString(_versionKey, v);

  /// Desktop settings changed on the phone while the desktop was out of
  /// reach ('auto_rewind', 'skip_back_s', ...): sent to it on reconnect,
  /// before its own values are read back.
  static const _pendingKey = 'settings_pending';
  Set<String> get pendingSettings =>
      (_prefs.getStringList(_pendingKey) ?? const []).toSet();
  Future<void> savePendingSettings(Set<String> keys) => keys.isEmpty
      ? _prefs.remove(_pendingKey)
      : _prefs.setStringList(_pendingKey, keys.toList()..sort());

  /// The desktop's library as last seen (`{"docs": [...], "collections":
  /// [...]}`, the api's own JSON), so the Library shows offline too.
  static const _libraryKey = 'library_cache.v1';
  String? get cachedLibrary => _prefs.getString(_libraryKey);
  Future<void> saveCachedLibrary(String json) =>
      _prefs.setString(_libraryKey, json);

  /// The desktop's global `start_at_body` ("start books at the first
  /// chapter"), cached so Settings shows it, and can change it, offline.
  bool get startAtBody => _prefs.getBool('start_at_body') ?? true;
  Future<void> saveStartAtBody(bool v) => _prefs.setBool('start_at_body', v);

  /// The languages being learned ("es"), set on the desktop.
  static const _learningKey = 'languages_learning';
  List<String> get languagesLearning =>
      _prefs.getStringList(_learningKey) ?? const [];
  Future<void> saveLanguagesLearning(List<String> v) =>
      _prefs.setStringList(_learningKey, v);

  /// The desktop's global `auto_rewind` setting, cached so it applies while
  /// offline (default on until the desktop says otherwise).
  bool get autoRewind => _prefs.getBool('auto_rewind') ?? true;
  Future<void> saveAutoRewind(bool v) => _prefs.setBool('auto_rewind', v);

  /// The desktop's global skip back / forward seconds (10/15/30/45/60),
  /// cached so the buttons, notification and lock screen work offline.
  int get skipBackS => _prefs.getInt('skip_back_s') ?? 15;
  int get skipForwardS => _prefs.getInt('skip_forward_s') ?? 30;
  Future<void> saveSkipBackS(int v) => _prefs.setInt('skip_back_s', v);
  Future<void> saveSkipForwardS(int v) => _prefs.setInt('skip_forward_s', v);

  /// Phone-only (never synced): a shake extends the running sleep timer.
  bool get shakeToExtend => _prefs.getBool('shake_to_extend') ?? true;
  Future<void> saveShakeToExtend(bool v) =>
      _prefs.setBool('shake_to_extend', v);
}

enum UploadStatus { queued, uploading, done, failed }

class UploadItem {
  UploadItem({
    required this.id,
    required this.path,
    required this.name,
    this.status = UploadStatus.queued,
    this.error,
    this.progress = 0,
    DateTime? addedAt,
    this.firstAttemptAt,
    this.reuse = false,
  }) : addedAt = addedAt ?? DateTime.now();
  final String id;
  final String path;
  final String name;
  UploadStatus status;
  String? error;
  double progress; // not persisted

  /// The book it became on the computer, once sent (not persisted).
  String? docId;
  final DateTime addedAt;

  /// When the first upload attempt started (persisted, survives re-queueing).
  /// Non-null on a queued item means an earlier attempt may have reached the
  /// desktop even though its response was lost.
  DateTime? firstAttemptAt;

  /// If the desktop has this very file already, it isn't added again.
  final bool reuse;

  Map<String, dynamic> toJson() => {
    'id': id,
    'path': path,
    'name': name,
    'status': status.name,
    'error': error,
    'added_at': addedAt.toIso8601String(),
    'first_attempt_at': firstAttemptAt?.toIso8601String(),
    'reuse': reuse,
  };

  factory UploadItem.fromJson(Map<String, dynamic> j) {
    var st = UploadStatus.values.firstWhere(
      (s) => s.name == j['status'],
      orElse: () => UploadStatus.queued,
    );
    // A transfer interrupted by process death goes back in the queue.
    if (st == UploadStatus.uploading) st = UploadStatus.queued;
    return UploadItem(
      id: j['id'] as String,
      path: j['path'] as String,
      name: j['name'] as String,
      status: st,
      error: j['error'] as String?,
      addedAt: DateTime.tryParse(j['added_at'] as String? ?? ''),
      firstAttemptAt: DateTime.tryParse(j['first_attempt_at'] as String? ?? ''),
      reuse: j['reuse'] == true,
    );
  }
}

/// Persistent list of books waiting to be sent (and, until the next start,
/// the ones sent since).
class UploadQueue {
  UploadQueue(this._prefs) {
    final raw = _prefs.getString(_key);
    if (raw != null) {
      try {
        items.addAll([
          for (final j in jsonDecode(raw) as List)
            UploadItem.fromJson(j as Map<String, dynamic>),
        ]);
      } catch (_) {}
      // Sent files live on as the computer's books: nothing to keep.
      items.removeWhere((i) => i.status == UploadStatus.done);
    }
  }
  final SharedPreferences _prefs;
  static const _key = 'upload_queue';
  final List<UploadItem> items = [];

  Future<void> save() =>
      _prefs.setString(_key, jsonEncode([for (final i in items) i.toJson()]));

  Future<UploadItem> add(String path, String name, {bool reuse = false}) async {
    final item = UploadItem(
      id: '${DateTime.now().microsecondsSinceEpoch}-${items.length}',
      path: path,
      name: name,
      reuse: reuse,
    );
    items.add(item);
    await save();
    return item;
  }

  Iterable<UploadItem> get pending => items.where(
    (i) => i.status == UploadStatus.queued || i.status == UploadStatus.failed,
  );

  Future<void> remove(String id) async {
    items.removeWhere((i) => i.id == id);
    await save();
  }
}
