import 'dart:convert';

import 'package:shared_preferences/shared_preferences.dart';

import '../protocol/listening_session.dart';

/// The phone's listening sessions (including ones the desktop has not seen
/// yet), in shared preferences.
class ListeningStore {
  ListeningStore(this._prefs);
  final SharedPreferences _prefs;
  static const _key = 'listening.v1';

  List<PhoneSession> load() {
    final raw = _prefs.getString(_key);
    if (raw == null) return [];
    try {
      return [
        for (final e in jsonDecode(raw) as List)
          PhoneSession.fromJson(e as Map<String, dynamic>),
      ];
    } catch (_) {
      return [];
    }
  }

  Future<void> save(List<PhoneSession> all) =>
      _prefs.setString(_key, jsonEncode([for (final s in all) s.toJson()]));

  Future<void> clear() => _prefs.remove(_key);
}
