import 'dart:async';
import 'dart:io' show SocketException;

import 'package:flutter/foundation.dart';

import '../logic/library_cache.dart';
import '../protocol/friendly_error.dart' show computerErrorText;
import '../protocol/models.dart';
import 'app_state.dart';
import 'download_manager.dart';

/// The computer's library as the phone last saw it: its books and
/// preparation queue. Its page (opened from its name in the Library) lists
/// it; the Library uses it to keep the details of the books on the phone up to date (#344).
///
/// Loaded when the computer comes in reach, whenever its library may have
/// changed ([AppState.libraryVersion]) and again and again while its page
/// shows ([refresh]: the computer doesn't say when something changes there);
/// kept on the phone for when it is out of reach.
class ComputerLibrary extends ChangeNotifier {
  ComputerLibrary({required this.app, required this.downloads}) {
    app.addListener(_onApp);
    docs = decodeLibraryCache(app.desktopStore.cachedLibrary);
    _onApp();
  }

  final AppState app;
  final DownloadManager downloads;

  /// Null until the computer has listed them (or a listing was kept).
  List<DocSummary>? docs;

  /// The computer's preparation queue; null until read, or on a desktop too
  /// old to share it.
  DesktopQueue? queue;

  /// Why the last listing failed, in words; null when it worked.
  String? error;

  /// Whether [docs] came from the computer since it was last in reach.
  bool fresh = false;

  bool _loading = false;

  /// Something changed while it was being read: what comes in can be from
  /// before that.
  bool _again = false;
  bool _wasConnected = false;
  int _seenVersion = -1;
  bool _disposed = false;

  void _onApp() {
    final c = app.isConnected;
    if (!c) fresh = false;
    if ((c && !_wasConnected) || app.libraryVersion != _seenVersion) {
      _seenVersion = app.libraryVersion;
      if (c) scheduleMicrotask(load);
    }
    _wasConnected = c;
  }

  static const unreachableText = 'Make sure Kotoba is open on your computer.';

  /// Looks again whether something changed on the computer, without being
  /// asked to: only while it is in reach, and a listing that fails says
  /// nothing (the next one is seconds away).
  Future<void> refresh() async {
    if (_loading || !app.isConnected) return;
    await _load(quiet: true);
  }

  /// Lists the computer's books again. While it is out of reach, tries to
  /// reach it first (pull to refresh).
  Future<void> load() => _load();

  Future<void> _load({bool quiet = false}) async {
    if (_disposed) return;
    if (_loading) {
      _again = true;
      return;
    }
    if (!app.isConnected) {
      await app.reconnect();
      if (!app.isConnected) return;
    }
    _loading = true;
    try {
      final listed = await app.api!.listDocs();
      await loadQueue();
      final kept = encodeLibraryCache(listed);
      // Looking again every few seconds mostly finds nothing new.
      if (!quiet || kept != app.desktopStore.cachedLibrary) {
        // The books on the phone take the computer's newest details; a book
        // saved here whose voice changed on the computer comes again.
        // An older version's listing holds the collections the phone took
        // over: it stays until they are saved.
        final saved = downloads.collections.save();
        unawaited(downloads.noteLibrary(listed));
        if (saved) await app.desktopStore.saveCachedLibrary(kept);
      }
      if (_disposed) return;
      docs = listed;
      error = null;
      fresh = true;
      notifyListeners();
    } catch (e) {
      app.noteTransportError(e);
      if (_disposed || quiet) return;
      error = e is ApiException ? computerErrorText : unreachableText;
      notifyListeners();
    } finally {
      _loading = false;
      final again = _again;
      _again = false;
      if (again && !_disposed && app.isConnected) scheduleMicrotask(load);
    }
  }

  /// The computer's collections now, for an import: never kept or followed
  /// (the phone has its own). Tries to reach the computer first; throws when
  /// it can't be read.
  Future<List<PhoneCollection>> readCollections() async {
    if (!app.isConnected) await app.reconnect();
    if (!app.isConnected) throw const SocketException('no computer in reach');
    try {
      return await app.api!.listCollections();
    } catch (e) {
      app.noteTransportError(e);
      rethrow;
    }
  }

  /// Takes [id] out of the list at once (moved to the computer's Trash).
  void dropDocs(Set<String> ids) {
    final d = docs;
    if (d == null) return;
    docs = [
      for (final x in d)
        if (!ids.contains(x.id)) x,
    ];
    notifyListeners();
  }

  /// Reads the computer's preparation queue.
  Future<void> loadQueue() async {
    final api = app.api;
    if (api == null || _disposed) return;
    DesktopQueue? q;
    try {
      q = await api.desktopQueue();
    } catch (_) {
      // An older desktop has no queue to share: the cards just don't say.
    }
    if (_disposed) return;
    queue = q;
    notifyListeners();
  }

  Set<String> get queuedIds => {
    for (final i in queue?.items ?? const <DesktopQueueItem>[]) i.docId,
  };

  @override
  void dispose() {
    _disposed = true;
    app.removeListener(_onApp);
    super.dispose();
  }
}
