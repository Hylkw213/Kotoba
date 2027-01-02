import 'dart:typed_data';

import 'package:flutter/material.dart';

import '../deps.dart';
import '../protocol/models.dart';
import '../state/local_books.dart';
import '../theme/tokens.dart';
import '../ui/ui.dart';

/// Cover bytes by doc id, least recently used first; at most
/// [_coverCacheMax] bytes are kept (a big library would otherwise keep
/// every cover it ever showed).
final _coverCache = <String, Uint8List?>{}; // insertion-ordered
final Map<String, Future<Uint8List?>> _coverLoading = {};
final Map<String, Future<Uint8List?>> _coverDone = {};
const _coverCacheMax = 24 * 1024 * 1024;
int _coverCacheBytes = 0;

void _remember(String docId, Uint8List? bytes) {
  _forget(docId);
  _coverCache[docId] = bytes;
  _coverCacheBytes += bytes?.length ?? 0;
  while (_coverCacheBytes > _coverCacheMax && _coverCache.length > 1) {
    _forget(_coverCache.keys.first);
  }
}

void _forget(String docId) {
  if (!_coverCache.containsKey(docId)) return;
  _coverCacheBytes -= _coverCache.remove(docId)?.length ?? 0;
  _coverDone.remove(docId);
}

/// Cover bytes already fetched for [docId] (null if not cached / no cover).
Uint8List? cachedCover(String docId) {
  if (!_coverCache.containsKey(docId)) return null;
  final b = _coverCache.remove(docId);
  _coverCache[docId] = b; // most recently used
  return b;
}

/// Looks the cover up in memory, then in the copy saved with a download (so
/// it works offline), then on the desktop; a cover fetched for a downloaded
/// book is saved for next time. Failures are not cached. The same future is
/// returned while the cover stays cached, so a rebuild doesn't restart a
/// [FutureBuilder].
Future<Uint8List?> loadCover(Deps deps, String docId) {
  if (_coverCache.containsKey(docId)) {
    final b = cachedCover(docId);
    return _coverDone[docId] ??= Future.value(b);
  }
  return _coverLoading.putIfAbsent(docId, () async {
    var ok = false;
    try {
      final saved = await deps.downloads.savedCover(docId);
      if (saved != null) {
        ok = true;
        _remember(docId, saved);
        return saved;
      }
      final api = deps.app.api;
      if (api == null || LocalBooks.owns(docId)) return null;
      final b = await api.cover(docId);
      ok = true;
      if (b != null && deps.downloads.hasDownloadFor(docId)) {
        await deps.downloads.saveCover(docId, b);
      }
      _remember(docId, b);
      return b;
    } catch (_) {
      return null;
    } finally {
      _coverLoading.remove(docId);
      if (!ok) _forget(docId);
    }
  });
}

/// Cover thumbnail (fetched once per book, cached in memory and, for
/// downloaded books, on disk).
class CoverImage extends StatelessWidget {
  CoverImage(
    DocSummary doc, {
    super.key,
    this.width = 56,
    this.height = 80,
    this.natural = false,
    this.shadow = false,
  }) : docId = doc.id,
       hasCover = doc.hasCover,
       title = doc.title;

  /// A cover by book id, when only a download is at hand.
  const CoverImage.id(
    this.docId, {
    super.key,
    this.width = 56,
    this.height = 80,
    this.natural = false,
    this.shadow = false,
    this.title,
  }) : hasCover = true;

  final String docId;
  final bool hasCover;
  final double width, height;

  /// Typeset on the placeholder when there is no cover image (null: a quiet
  /// icon instead).
  final String? title;

  /// Show the whole cover at its own aspect ratio (height [height], at most
  /// [width] wide) instead of cropping it to the [width] x [height] box.
  final bool natural;

  /// A soft drop shadow under the cover.
  final bool shadow;

  @override
  Widget build(BuildContext context) {
    final cs = Theme.of(context).colorScheme;
    Widget lift(Widget c) => !shadow
        ? c
        : DecoratedBox(
            decoration: BoxDecoration(
              borderRadius: BorderRadius.circular(Radii.sm),
              boxShadow: [
                BoxShadow(
                  color: cs.shadow.withValues(alpha: 0.18),
                  blurRadius: 8,
                  offset: const Offset(0, 2),
                ),
              ],
            ),
            child: c,
          );
    final placeholder = lift(
      Container(
        width: width,
        height: height,
        decoration: BoxDecoration(
          color: cs.surfaceContainerHigh,
          borderRadius: BorderRadius.circular(Radii.sm),
        ),
        child: title == null || title!.trim().isEmpty || width < 80
            ? Icon(
                Icons.menu_book_rounded,
                color: cs.onSurfaceVariant,
                size: (width * 0.45).clamp(16.0, 72.0),
              )
            : Padding(
                padding: EdgeInsets.all(
                  (width * 0.1).clamp(Space.s4, Space.s7),
                ),
                // RichText + no semantics: purely decorative, the title is
                // already shown next to the cover.
                child: ExcludeSemantics(
                  child: Align(
                    alignment: Alignment.topLeft,
                    child: RichText(
                      key: const Key('cover-placeholder-title'),
                      maxLines: 5,
                      overflow: TextOverflow.ellipsis,
                      // Grows a little with the font size, never past the
                      // cover (it's decoration; the real title is beside it).
                      textScaler: MediaQuery.textScalerOf(
                        context,
                      ).clamp(maxScaleFactor: 1.3),
                      text: TextSpan(
                        text: ownDirection(title!.trim()),
                        style: Theme.of(context).textTheme.titleSmall?.copyWith(
                          color: cs.onSurfaceVariant,
                          fontWeight: FontWeight.w600,
                        ),
                      ),
                    ),
                  ),
                ),
              ),
      ),
    );
    if (!hasCover) return placeholder;
    final deps = Deps.maybeOf(context);
    if (deps == null) return placeholder;
    final future = loadCover(deps, docId);
    // Decoded at the size it is shown, not the file's (a 1600px cover in a
    // 140dp cell would hold ~10 MB of pixels).
    final decodeH = (height * MediaQuery.devicePixelRatioOf(context)).round();
    return FutureBuilder<Uint8List?>(
      future: future,
      // A cached cover shows on the first frame, no placeholder flash.
      initialData: cachedCover(docId),
      builder: (context, snap) {
        final bytes = snap.data;
        if (bytes == null) return placeholder;
        if (natural) {
          return lift(
            ClipRRect(
              borderRadius: BorderRadius.circular(Radii.sm),
              child: ConstrainedBox(
                constraints: BoxConstraints(maxWidth: width),
                child: Image.memory(
                  bytes,
                  height: height,
                  cacheHeight: decodeH,
                  fit: BoxFit.contain,
                  gaplessPlayback: true,
                ),
              ),
            ),
          );
        }
        return lift(
          ClipRRect(
            borderRadius: BorderRadius.circular(Radii.sm),
            child: Image.memory(
              bytes,
              width: width,
              height: height,
              cacheHeight: decodeH,
              fit: BoxFit.cover,
              gaplessPlayback: true,
            ),
          ),
        );
      },
    );
  }
}
