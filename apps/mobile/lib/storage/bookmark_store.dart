import 'dart:convert';

import 'package:shared_preferences/shared_preferences.dart';

import '../protocol/bookmark.dart';

/// The phone's copy of all bookmarks (including edits and deletes not yet
/// synced) and the sync cursor, in shared preferences.
class BookmarkStore {
  BookmarkStore(this._prefs);
  final SharedPreferences _prefs;
  static const _key = 'bookmarks.v1';
  static const _cursor = 'bookmarks.cursor';

  List<PhoneBookmark> load() {
    final raw = _prefs.getString(_key);
    if (raw == null) return [];
    try {
      return [
        for (final e in jsonDecode(raw) as List)
          PhoneBookmark.fromJson(e as Map<String, dynamic>),
      ];
    } catch (_) {
      return [];
    }
  }

  Future<void> save(List<PhoneBookmark> all) =>
      _prefs.setString(_key, jsonEncode([for (final b in all) b.toJson()]));

  /// The newest desktop `updated_at` merged so far (null: nothing yet).
  String? get cursor => _prefs.getString(_cursor);
  Future<void> saveCursor(String? v) =>
      v == null ? _prefs.remove(_cursor) : _prefs.setString(_cursor, v);

  /// Forgets everything (the pairing it belonged to is gone).
  Future<void> clear() async {
    await _prefs.remove(_key);
    await _prefs.remove(_cursor);
  }
}
