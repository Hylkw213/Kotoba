// Offline-first bookmark sync decisions. Pure Dart.
import '../../protocol/bookmark.dart';

/// Merges the desktop's changed bookmarks ([remote], from
/// `updated_since`, tombstones included) into the phone's [local] list.
///
/// Last write wins on `updated_at`, per bookmark: a local change that has not
/// reached the desktop yet ([PhoneBookmark.dirty]) survives unless the
/// desktop's copy is strictly newer. A remote tombstone removes the bookmark.
/// A tombstone made here that the desktop has not seen is a dirty record and
/// stays until pushed. Bookmarks the phone does not know and the desktop
/// already deleted are not added.
List<PhoneBookmark> mergeRemote(
  List<PhoneBookmark> local,
  List<PhoneBookmark> remote,
) {
  final byId = {for (final b in local) b.id: b};
  for (final r in remote) {
    final l = byId[r.id];
    if (l == null) {
      if (!r.isDeleted) byId[r.id] = r;
      continue;
    }
    final remoteNewer = r.updated.isAfter(l.updated);
    if (l.dirty && !remoteNewer) continue; // our pending change wins
    if (!l.dirty && !remoteNewer && !r.updated.isAtSameMomentAs(l.updated)) {
      continue; // already have something newer
    }
    if (r.isDeleted) {
      byId.remove(r.id);
    } else {
      byId[r.id] = r;
    }
  }
  return byId.values.toList();
}

/// The cursor for the next `updated_since`: the newest `synced_at` among
/// [remote] (the desktop's own clock at the moment it stored each row, so
/// neither phone clock skew nor a phone-made `updated_at` can move it past a
/// later desktop edit); [previous] when nothing is newer. The desktop's
/// filter is inclusive, so the boundary row comes again; [mergeRemote] is
/// idempotent. An older desktop sends no `synced_at`: its newest
/// `updated_at` is used then.
String? nextCursor(String? previous, List<PhoneBookmark> remote) {
  DateTime? best = previous == null ? null : DateTime.tryParse(previous);
  var bestText = previous;
  for (final r in remote) {
    final text = r.syncedAt ?? r.updatedAt;
    final at = DateTime.tryParse(text);
    if (at == null) continue;
    if (best == null || at.isAfter(best)) {
      best = at;
      bestText = text;
    }
  }
  return bestText;
}

/// Orders bookmarks as they appear in a book: sentence ids are
/// `b<block>:s<n>`, positional, so (block, sentence) is book order.
int compareByPosition(PhoneBookmark a, PhoneBookmark b) {
  final ka = _key(a.sentenceId), kb = _key(b.sentenceId);
  if (ka == null || kb == null) return a.createdAt.compareTo(b.createdAt);
  final c = ka.$1.compareTo(kb.$1);
  if (c != 0) return c;
  final s = ka.$2.compareTo(kb.$2);
  return s != 0 ? s : a.createdAt.compareTo(b.createdAt);
}

(int, int)? _key(String id) {
  final m = RegExp(r'^b(\d+):s(\d+)$').firstMatch(id);
  return m == null ? null : (int.parse(m.group(1)!), int.parse(m.group(2)!));
}
