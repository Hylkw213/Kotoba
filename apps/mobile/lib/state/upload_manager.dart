import 'dart:io';

import 'package:flutter/foundation.dart';
import 'package:path/path.dart' as p;

import '../platform.dart';
import '../protocol/kotoba_api.dart';
import '../protocol/models.dart';
import '../storage/stores.dart';
import 'app_state.dart';

/// The book formats Kotoba reads, with their mime type and magic bytes
/// (a MOBI's come after its 60-byte database header).
enum BookFormat {
  pdf('application/pdf', 0, [0x25, 0x50, 0x44, 0x46, 0x2D]), // %PDF-
  epub('application/epub+zip', 0, [0x50, 0x4B, 0x03, 0x04]), // zip
  mobi('application/x-mobipocket-ebook', 60, [
    0x42, 0x4F, 0x4F, 0x4B, 0x4D, 0x4F, 0x42, 0x49, // BOOKMOBI
  ]);

  const BookFormat(this.mime, this.magicOffset, this.magic);

  final String mime;
  final int magicOffset;
  final List<int> magic;
}

/// How many of a file's first bytes [hasBookMagic] needs.
const int kBookMagicBytes = 68;

/// The format the name claims, else the one the mime type claims.
BookFormat? bookFormat(String name, [String? mime]) {
  final n = name.toLowerCase();
  for (final f in BookFormat.values) {
    if (n.endsWith('.${f.name}')) return f;
  }
  for (final f in BookFormat.values) {
    if (mime == f.mime) return f;
  }
  return null;
}

bool isBookFile(String name, [String? mime]) => bookFormat(name, mime) != null;

/// True when [head] (a file's first [kBookMagicBytes]) matches the format
/// the name/mime claims.
bool hasBookMagic(List<int> head, BookFormat format) {
  final at = format.magicOffset;
  final magic = format.magic;
  if (head.length < at + magic.length) return false;
  for (var i = 0; i < magic.length; i++) {
    if (head[at + i] != magic[i]) return false;
  }
  return true;
}

/// Sends books to the desktop; queues them persistently while it's not
/// reachable and uploads on the next connect.
class UploadManager extends ChangeNotifier {
  UploadManager({
    required this.queue,
    required this.app,
    required this.stagingDir,
    KeepAlive? keepAlive,
  }) : _keepAlive = keepAlive ?? NoopKeepAlive() {
    app.addListener(_onApp);
  }

  final UploadQueue queue;
  final AppState app;
  final Directory stagingDir;
  final KeepAlive _keepAlive;
  bool _busy = false;
  bool _wasConnected = false;

  List<UploadItem> get items => queue.items;

  void _onApp() {
    final c = app.isConnected;
    if (c && !_wasConnected) flush();
    _wasConnected = c;
  }

  /// Copies [path] into app storage (the source may be a cache file) and
  /// queues it. Returns false when it isn't a PDF, EPUB or MOBI.
  Future<bool> enqueue(String path, {String? name, String? mime}) async {
    final fname = name ?? p.basename(path);
    final format = bookFormat(fname, mime);
    if (format == null) return false;
    // Cheap content check before queueing: the extension/mime is only a claim.
    try {
      final raf = await File(path).open();
      try {
        final head = await raf.read(kBookMagicBytes);
        if (!hasBookMagic(head, format)) return false;
      } finally {
        await raf.close();
      }
    } catch (_) {
      return false;
    }
    await stagingDir.create(recursive: true);
    final stamp = DateTime.now().microsecondsSinceEpoch;
    var safe = fname;
    if (!isBookFile(safe)) {
      safe = '$safe.${format.name}';
    }
    final dest = File(p.join(stagingDir.path, '$stamp-$safe'));
    await File(path).copy(dest.path);
    await queue.add(dest.path, safe);
    notifyListeners();
    flush();
    return true;
  }

  Future<void> retry(UploadItem i) async {
    i.status = UploadStatus.queued;
    i.error = null;
    await queue.save();
    notifyListeners();
    flush();
  }

  Future<void> remove(UploadItem i) async {
    try {
      await File(i.path).delete();
    } catch (_) {}
    await queue.remove(i.id);
    notifyListeners();
  }

  Future<void> clearFinished() async {
    await queue.clearFinished();
    notifyListeners();
  }

  Future<void> flush() async {
    if (_busy) return;
    _busy = true;
    try {
      // Re-check after each round with no await between the check and
      // clearing `_busy`: an item enqueued during the round's tail (whose own
      // flush() bounced off `_busy`) must not be stranded.
      do {
        var any = false;
        while (app.isConnected && _hasQueued) {
          if (!any) {
            any = true;
            await _keepAlive.begin(
              'Sending books to ${app.desktop?.name ?? 'your computer'}',
            );
          }
          await _upload(
            queue.items.firstWhere((i) => i.status == UploadStatus.queued),
          );
        }
        if (any) {
          await _keepAlive.end();
          app.bumpLibrary();
        }
      } while (app.isConnected && _hasQueued);
    } finally {
      _busy = false;
    }
  }

  bool get _hasQueued =>
      queue.items.any((i) => i.status == UploadStatus.queued);

  Future<void> _upload(UploadItem i) async {
    final api = app.api;
    if (api == null) return;
    final earlier = i.firstAttemptAt;
    i.firstAttemptAt ??= DateTime.now();
    i.status = UploadStatus.uploading;
    i.progress = 0;
    i.error = null;
    notifyListeners();
    await queue.save(); // persists firstAttemptAt before any bytes leave
    try {
      final f = File(i.path);
      if (!await f.exists()) throw const FileSystemException('File is gone');
      // A previous attempt (crash / lost response) may have landed: look for
      // the book on the desktop before sending it again.
      if (earlier != null && await _alreadyOnDesktop(api, i, earlier)) {
        i.status = UploadStatus.done;
        i.progress = 1;
        try {
          await f.delete();
        } catch (_) {}
        await queue.save();
        notifyListeners();
        return;
      }
      await api.uploadDocument(
        f,
        filename: i.name,
        onProgress: (d, t) {
          i.progress = t == null || t == 0 ? 0 : d / t;
          notifyListeners();
        },
      );
      i.status = UploadStatus.done;
      i.progress = 1;
      try {
        await f.delete();
      } catch (_) {}
    } on ApiException catch (e) {
      // The desktop looked at it and said no (not a transport problem).
      i.status = UploadStatus.failed;
      i.error = e.status == 400
          ? 'Not a supported book'
          : "Couldn't send. Try again";
    } catch (e) {
      // Transport failure: keep it queued for the next connect.
      i.status = UploadStatus.queued;
      i.error = 'Waiting to send · sends when your computer is back';
      app.noteTransportError(e);
    }
    await queue.save();
    notifyListeners();
  }

  /// A doc with this filename created after [since] (minus a little clock
  /// skew allowance) means the earlier attempt reached the desktop.
  Future<bool> _alreadyOnDesktop(
    KotobaApi api,
    UploadItem i,
    DateTime since,
  ) async {
    final docs = await api.listDocs();
    final cutoff = since.toUtc().subtract(const Duration(minutes: 2));
    final want = {
      i.name.toLowerCase(),
      sanitizeMultipartFilename(i.name).toLowerCase(),
    };
    for (final d in docs) {
      final created = DateTime.tryParse(d.createdAt ?? '');
      if (created == null || created.toUtc().isBefore(cutoff)) continue;
      if (want.contains(d.filename.toLowerCase())) return true;
    }
    return false;
  }

  @override
  void dispose() {
    app.removeListener(_onApp);
    super.dispose();
  }
}
