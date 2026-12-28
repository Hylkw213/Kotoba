import 'dart:typed_data';

import 'package:flutter/material.dart';

import '../deps.dart';
import '../protocol/book_text.dart';
import '../state/local_books.dart';
import '../theme/tokens.dart';

/// Bytes of one of a book's pictures, or null when it is not available.
typedef BookImageLoader =
    Future<Uint8List?> Function(String docId, String name);

final _memory = <String, Uint8List>{};
const _memoryMax = 24;

/// The loader the app uses: memory, then the copy saved with a download
/// (works offline), then the desktop through the authenticated api; a
/// picture fetched for a downloaded book is saved for next time. Failures
/// are not remembered.
BookImageLoader bookImageLoader(Deps deps) => (docId, name) async {
  final key = '$docId/$name';
  final hit = _memory.remove(key);
  if (hit != null) return _memory[key] = hit; // most recently used last
  Uint8List? bytes;
  final store = deps.downloads.chunkStore;
  final own = LocalBooks.owns(docId);
  bytes = own
      ? await deps.downloads.local.readImage(docId, name)
      : await store.readImage(docId, name);
  if (bytes == null && !own) {
    final api = deps.app.api;
    if (api == null) return null;
    bytes = await api.docImage(docId, name);
    if (bytes != null && store.hasBook(docId)) {
      try {
        await store.saveImage(docId, name, bytes);
      } catch (_) {}
    }
  }
  if (bytes != null) {
    _memory[key] = bytes;
    if (_memory.length > _memoryMax) _memory.remove(_memory.keys.first);
  }
  return bytes;
};

/// A picture of the book, inline in the read-along text, at its own aspect
/// ratio. Tap opens it full screen to zoom.
class BookImageTile extends StatefulWidget {
  const BookImageTile({
    super.key,
    required this.docId,
    required this.image,
    required this.loader,
  });
  final String docId;
  final BookImage image;
  final BookImageLoader loader;

  @override
  State<BookImageTile> createState() => _BookImageTileState();
}

class _BookImageTileState extends State<BookImageTile> {
  late Future<Uint8List?> _bytes;

  @override
  void initState() {
    super.initState();
    _load();
  }

  @override
  void didUpdateWidget(BookImageTile old) {
    super.didUpdateWidget(old);
    if (old.image.name != widget.image.name || old.docId != widget.docId) {
      _load();
    }
  }

  void _load() {
    _bytes = widget
        .loader(widget.docId, widget.image.name)
        .catchError((Object _) => null);
  }

  @override
  Widget build(BuildContext context) {
    final cs = Theme.of(context).colorScheme;
    final img = widget.image;
    final ratio = img.width > 0 && img.height > 0
        ? img.width / img.height
        : 4 / 3;
    // "image" is the extractor's placeholder, not a description.
    final alt = img.alt.trim().toLowerCase() == 'image' ? '' : img.alt.trim();
    return FutureBuilder<Uint8List?>(
      future: _bytes,
      builder: (context, snap) {
        final bytes = snap.data;
        final done = snap.connectionState == ConnectionState.done;
        if (done && bytes == null) {
          // Neither saved nor reachable: a small marker, not a blank page.
          return Container(
            key: const Key('book-image-missing'),
            height: 40,
            alignment: Alignment.center,
            child: Icon(
              Icons.image_not_supported_outlined,
              size: 20,
              color: cs.onSurfaceVariant,
            ),
          );
        }
        Widget child;
        if (bytes == null) {
          child = ColoredBox(color: cs.surfaceContainerHighest);
        } else {
          child = Image.memory(
            bytes,
            fit: BoxFit.contain,
            gaplessPlayback: true,
            errorBuilder: (_, _, _) =>
                ColoredBox(color: cs.surfaceContainerHighest),
          );
        }
        final VoidCallback? open = bytes == null
            ? null
            : () => Navigator.of(context).push(
                MaterialPageRoute<void>(
                  fullscreenDialog: true,
                  builder: (_) => _FullScreenImage(bytes: bytes),
                ),
              );
        return Center(
          child: ConstrainedBox(
            constraints: const BoxConstraints(maxHeight: 420),
            child: AspectRatio(
              aspectRatio: ratio,
              // One node for TalkBack: the picture, what it shows, and that
              // a tap shows it larger.
              child: Semantics(
                container: true,
                image: true,
                label: alt.isEmpty ? 'Picture from the book' : alt,
                onTap: open,
                onTapHint: 'show larger',
                child: GestureDetector(
                  key: const Key('book-image'),
                  excludeFromSemantics: true,
                  onTap: open,
                  child: ClipRRect(
                    borderRadius: BorderRadius.circular(Radii.md),
                    child: child,
                  ),
                ),
              ),
            ),
          ),
        );
      },
    );
  }
}

class _FullScreenImage extends StatelessWidget {
  const _FullScreenImage({required this.bytes});
  final Uint8List bytes;

  @override
  Widget build(BuildContext context) {
    return Scaffold(
      backgroundColor: Colors.black,
      appBar: AppBar(
        backgroundColor: Colors.black,
        foregroundColor: Colors.white,
      ),
      body: InteractiveViewer(
        key: const Key('book-image-zoom'),
        maxScale: 6,
        child: Center(child: Image.memory(bytes, fit: BoxFit.contain)),
      ),
    );
  }
}
