import 'dart:async';

import 'package:flutter/foundation.dart';

import '../platform.dart';
import '../protocol/models.dart';
import 'app_state.dart';
import 'download_manager.dart';
import 'export_tracker.dart';

/// M4B before everything else (stable otherwise): when the desktop delivers
/// both formats of one book together, the M4B is the one that gets downloaded.
List<InboxItem> orderInboxItems(List<InboxItem> items) {
  int rank(InboxItem i) => (i.format ?? '').toLowerCase() == 'm4b' ? 0 : 1;
  final indexed = items.indexed.toList()
    ..sort((a, b) {
      final r = rank(a.$2).compareTo(rank(b.$2));
      return r != 0 ? r : a.$1.compareTo(b.$1);
    });
  return [for (final e in indexed) e.$2];
}

/// Whether an inbox [item] should be downloaded automatically: not when the
/// phone already has (or is downloading) that book in another format. The
/// other format stays available on the book screen. A file with some chapters
/// is neither kept away by the book nor keeps the book away.
bool shouldAutoDownload(InboxItem item, DownloadManager downloads) {
  if (downloads.forExport(item.exportId) != null) return true; // handled
  if (item.chapters != null) return true;
  final fmt = (item.format ?? '').toLowerCase();
  bool other(String docId, String format, String exportId) =>
      docId == item.docId &&
      exportId != item.exportId &&
      format.toLowerCase() != fmt;
  if (downloads.downloads.any(
    (d) => d.isWhole && other(d.docId, d.format, d.exportId),
  )) {
    return false;
  }
  return !downloads.active.values.any(
    (a) =>
        a.status == ActiveStatus.running &&
        a.chapters == null &&
        other(a.docId, a.format, a.exportId),
  );
}

/// The book's own title: the computer adds the chapters to it
/// ("Moby Dick - Chapters 3-4"), which the phone shows apart.
String bookTitleOf(InboxItem item) {
  final end = ' - ${item.chapters}';
  return item.chapters != null && item.title.endsWith(end)
      ? item.title.substring(0, item.title.length - end.length)
      : item.title;
}

/// "Send to phone": while connected, keeps one long-poll on
/// `GET /phone/v1/inbox?wait=25` running. Every item is downloaded
/// automatically (through the [DownloadManager]), a notification is shown
/// when it finishes, and only then is it acked. Items already downloaded are
/// just acked (dedupe by export id), and so are items the computer no longer
/// has (410: the export was deleted there).
class InboxManager extends ChangeNotifier {
  InboxManager({
    required this.app,
    required this.downloads,
    Notifier? notifier,
    this.tracker,
    this.wait = 25,
    this.retryDelay = const Duration(seconds: 5),
  }) : _notifier = notifier ?? NoopNotifier() {
    app.addListener(_onApp);
    _onApp();
  }

  final AppState app;
  final DownloadManager downloads;
  final Notifier _notifier;
  final int wait;

  /// Exports this phone started: the tracker posts "ready to play" for
  /// those, so the generic "received" notification is skipped.
  final ExportTracker? tracker;

  /// Pause after a failed item/poll so an unacked item is not hammered.
  final Duration retryDelay;

  bool _running = false;
  bool _disposed = false;
  CancelToken? _poll;

  /// Titles received since launch (for tests / UI).
  final List<String> received = [];

  void _onApp() {
    if (app.isConnected) {
      if (!_running) unawaited(_loop());
    } else {
      _poll?.cancel();
    }
  }

  Future<void> _loop() async {
    _running = true;
    try {
      while (!_disposed && app.isConnected) {
        final api = app.api!;
        final token = _poll = CancelToken();
        List<InboxItem> items;
        try {
          items = await api.inbox(wait: wait, cancel: token);
          app.pool?.noteHello();
        } on TransferCancelled {
          break;
        } on ApiException catch (e) {
          if (e.unauthorized) {
            app.noteTransportError(e);
            break;
          }
          // 404/501: a desktop without inbox support. Back off quietly.
          await Future<void>.delayed(retryDelay * 6);
          continue;
        } catch (e) {
          if (!token.isCancelled) app.noteTransportError(e);
          break;
        }
        var failed = false;
        for (final item in orderInboxItems(items)) {
          if (!await _handle(item)) failed = true;
        }
        if (failed) await Future<void>.delayed(retryDelay);
      }
    } finally {
      _running = false;
      _poll = null;
    }
    // Connection came back while we were winding down.
    if (!_disposed && app.isConnected) unawaited(_loop());
  }

  /// Returns true when the item is finished (downloaded and acked).
  Future<bool> _handle(InboxItem item) async {
    var have = downloads.forExport(item.exportId);
    // Checked first: the tracker drops its row as soon as the file lands.
    final wasTracked = tracker?.isTracked(item.exportId) ?? false;
    if (have == null && !shouldAutoDownload(item, downloads)) {
      // Another format of this book is already here: skip, ack so it is not
      // redelivered. It stays downloadable from the book screen.
      return _ack(item);
    }
    if (have == null) {
      final doc = DocSummary(
        id: item.docId,
        title: bookTitleOf(item),
        filename: '',
        format: item.format ?? '',
        status: 'ready',
        hasCover: false,
      );
      final export = ExportItem(
        jobId: item.exportId,
        status: 'done',
        progress: 100, // api scale: 0-100 percent
        format: item.format,
        sizeBytes: item.sizeBytes,
        chapters: item.chapters,
      );
      await downloads.start(doc, export);
      have = downloads.forExport(item.exportId);
      if (have == null) {
        // Failed (kept as a failed entry); clear it so the next try is clean.
        final gone = downloads.active[item.exportId]?.gone ?? false;
        downloads.dismissFailed(item.exportId);
        // The computer no longer has the export (deleted there): it can never
        // download, so ack it instead of asking again forever (#241).
        if (gone) return _ack(item);
        return false;
      }
      received.add(item.title);
      if (!wasTracked) {
        await _notifier.show(
          'Kotoba',
          '${item.title} received from ${app.desktop?.name ?? 'your computer'}',
        );
      }
      notifyListeners();
    }
    return _ack(item);
  }

  Future<bool> _ack(InboxItem item) async {
    try {
      await app.api?.ackInbox([item.id]);
    } on ApiException catch (e) {
      app.noteTransportError(e);
      return false;
    } catch (_) {
      return false;
    }
    return true;
  }

  @override
  void dispose() {
    _disposed = true;
    app.removeListener(_onApp);
    _poll?.cancel();
    super.dispose();
  }
}
