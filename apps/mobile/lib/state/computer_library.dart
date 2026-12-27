import 'dart:async';

import 'package:flutter/foundation.dart';

import '../logic/library_cache.dart';
import '../protocol/friendly_error.dart' show computerErrorText;
import '../protocol/models.dart';
import 'app_state.dart';
import 'download_manager.dart';

/// The computer's library as the phone last saw it: its books, collections
/// and preparation queue. Its page (opened from its name in the Library) lists it; the Library uses it to
/// keep the details of the books on the phone up to date (#344).
///
/// Loaded when the computer comes in reach and whenever its library may
/// have changed ([AppState.libraryVersion]); kept on the phone for when it
/// is out of reach.
class ComputerLibrary extends ChangeNotifier {
  ComputerLibrary({required this.app, required this.downloads}) {
    app.addListener(_onApp);
    final cached = decodeLibraryCache(app.desktopStore.cachedLibrary);
    if (cached != null) {
      docs = cached.docs;
      collections = cached.collections;
    }
    _onApp();
  }

  final AppState app;
  final DownloadManager downloads;

  /// Null until the computer has listed them (or a listing was kept).
  List<DocSummary>? docs;
  List<PhoneCollection> collections = const [];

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
  Timer? _queueTimer;
  bool _disposed = false;

  /// Whether the queue is worth looking at again every few seconds (the
  /// computer's page is showing).
  bool watchQueue = false;

  void _onApp() {
    final c = app.isConnected;
    if (!c) fresh = false;
    if ((c && !_wasConnected) || app.libraryVersion != _seenVersion) {
      _seenVersion = app.libraryVersion;
      if (c) scheduleMicrotask(load);
    }
    _wasConnected = c;
  }

  String get unreachableText => app.desktop?.isServer ?? false
      ? 'Make sure the server is on, and this phone on its network.'
      : 'Make sure Kotoba is open on your computer.';

  /// Lists the computer's books again. While it is out of reach, tries to
  /// reach it first (pull to refresh).
  Future<void> load() async {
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
      // The books on the phone take the computer's newest details; a book
      // saved here whose voice changed on the computer comes again.
      unawaited(downloads.noteLibrary(listed));
      // Collections are optional: an older desktop has no such route.
      var cols = collections;
      try {
        cols = await app.api!.listCollections();
      } catch (_) {}
      await loadQueue();
      await app.desktopStore.saveCachedLibrary(
        encodeLibraryCache(listed, cols),
      );
      if (_disposed) return;
      docs = listed;
      collections = cols;
      error = null;
      fresh = true;
      notifyListeners();
    } catch (e) {
      app.noteTransportError(e);
      if (_disposed) return;
      error = e is ApiException ? computerErrorText : unreachableText;
      notifyListeners();
    } finally {
      _loading = false;
      final again = _again;
      _again = false;
      if (again && !_disposed && app.isConnected) scheduleMicrotask(load);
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

  /// Reads the computer's preparation queue; while books are in it and
  /// [watchQueue] is on, again every 10 s (the cards' "Preparing 40%"
  /// moves on).
  Future<void> loadQueue() async {
    _queueTimer?.cancel();
    _queueTimer = null;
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
    if (q != null && q.items.isNotEmpty) {
      _queueTimer = Timer(const Duration(seconds: 10), () {
        if (_disposed) return;
        if (app.isConnected && watchQueue) {
          unawaited(loadQueue());
        } else {
          // Picked up again by the next library load.
          _queueTimer = null;
        }
      });
    }
  }

  Set<String> get queuedIds => {
    for (final i in queue?.items ?? const <DesktopQueueItem>[]) i.docId,
  };

  @override
  void dispose() {
    _disposed = true;
    _queueTimer?.cancel();
    app.removeListener(_onApp);
    super.dispose();
  }
}
