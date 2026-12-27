import 'dart:io';

import 'package:path/path.dart' as p;

import '../protocol/kotoba_api.dart';
import '../state/local_books.dart';

/// Authority of the app's `CoverProvider`: `${applicationId}.covers` in the
/// Android manifest. The worktree hub's builds have an id of their own
/// (scripts/hub, android/app/build.gradle.kts) and pass it in.
const coverAuthority =
    '${String.fromEnvironment('KOTOBA_APP_ID', defaultValue: 'app.kotoba.companion')}.covers';

/// The URI the system media UI can read [f] through: the app's content
/// provider on Android (app-specific storage is closed to other apps there),
/// a plain `file://` URI elsewhere.
Uri coverUriFor(File f) => Platform.isAndroid
    ? Uri(scheme: 'content', host: coverAuthority, path: f.absolute.path)
    : Uri.file(f.path);

/// A local URI (see [coverUriFor]) of [docId]'s cover for the media
/// notification / lock screen, or null when the book has none (or it cannot be fetched now).
///
/// Uses the copy saved with a download ([saved]) when it exists; otherwise
/// the cover is fetched once from the desktop into [cacheDir] and reused.
Future<Uri?> coverArtUri({
  required String docId,
  required File saved,
  required Directory cacheDir,
  required KotobaApi? Function() api,
  Uri Function(File) toUri = coverUriFor,
}) async {
  try {
    final name = docId.replaceAll(RegExp(r'[^A-Za-z0-9._-]+'), '_');
    final f = File(p.join(cacheDir.path, '$name.img'));
    if (LocalBooks.owns(docId) && !await f.exists() && await saved.exists()) {
      // Beside the book, where the content provider lets nobody read.
      await f.parent.create(recursive: true);
      await saved.copy(f.path);
    }
    if (!LocalBooks.owns(docId) && await saved.exists()) return toUri(saved);
    if (await f.exists()) return toUri(f);
    final a = api();
    if (a == null || LocalBooks.owns(docId)) return null;
    final bytes = await a.cover(docId);
    if (bytes == null) return null;
    await f.parent.create(recursive: true);
    await f.writeAsBytes(bytes, flush: true);
    return toUri(f);
  } catch (_) {
    return null;
  }
}
