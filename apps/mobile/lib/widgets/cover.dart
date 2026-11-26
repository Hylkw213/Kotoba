import 'dart:typed_data';

import 'package:flutter/material.dart';

import '../app.dart';
import '../protocol/models.dart';

final Map<String, Uint8List?> _coverCache = {};
final Map<String, Future<Uint8List?>> _coverLoading = {};

/// Cover bytes already fetched for [docId] (null if not cached / no cover).
Uint8List? cachedCover(String docId) => _coverCache[docId];

/// Looks the cover up in memory, then in the copy saved with a download (so
/// it works offline), then on the desktop; a cover fetched for a downloaded
/// book is saved for next time. Failures are not cached.
Future<Uint8List?> loadCover(Deps deps, String docId) {
  if (_coverCache.containsKey(docId)) return Future.value(_coverCache[docId]);
  return _coverLoading.putIfAbsent(docId, () async {
    var ok = false;
    try {
      final saved = await deps.downloads.savedCover(docId);
      if (saved != null) {
        ok = true;
        return _coverCache[docId] = saved;
      }
      final api = deps.app.api;
      if (api == null) return null;
      final b = await api.cover(docId);
      ok = true;
      if (b != null && deps.downloads.hasDownloadFor(docId)) {
        await deps.downloads.saveCover(docId, b);
      }
      return _coverCache[docId] = b;
    } catch (_) {
      return null;
    } finally {
      _coverLoading.remove(docId);
      if (!ok) _coverCache.remove(docId);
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
              borderRadius: BorderRadius.circular(4),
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
          borderRadius: BorderRadius.circular(4),
        ),
        child: title == null || title!.trim().isEmpty || width < 80
            ? Icon(
                Icons.menu_book_rounded,
                color: cs.onSurfaceVariant,
                size: (width * 0.45).clamp(16.0, 72.0),
              )
            : Padding(
                padding: EdgeInsets.all((width * 0.1).clamp(8.0, 16.0)),
                // RichText + no semantics: purely decorative, the title is
                // already shown next to the cover.
                child: ExcludeSemantics(
                  child: Align(
                    alignment: Alignment.topLeft,
                    child: RichText(
                      key: const Key('cover-placeholder-title'),
                      maxLines: 5,
                      overflow: TextOverflow.ellipsis,
                      textScaler: MediaQuery.textScalerOf(context),
                      text: TextSpan(
                        text: title!.trim(),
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
    return FutureBuilder<Uint8List?>(
      future: future,
      builder: (context, snap) {
        final bytes = snap.data;
        if (bytes == null) return placeholder;
        if (natural) {
          return lift(
            ClipRRect(
              borderRadius: BorderRadius.circular(4),
              child: ConstrainedBox(
                constraints: BoxConstraints(maxWidth: width),
                child: Image.memory(
                  bytes,
                  height: height,
                  fit: BoxFit.contain,
                  gaplessPlayback: true,
                ),
              ),
            ),
          );
        }
        return lift(
          ClipRRect(
            borderRadius: BorderRadius.circular(4),
            child: Image.memory(
              bytes,
              width: width,
              height: height,
              fit: BoxFit.cover,
              gaplessPlayback: true,
            ),
          ),
        );
      },
    );
  }
}
