import 'dart:async';

import 'package:flutter/material.dart';

import '../app.dart';
import '../state/phone_voices.dart';
import '../epub/zip_file.dart' show EpubProblem;
import '../protocol/friendly_error.dart';
import '../protocol/models.dart';
import '../state/app_state.dart';
import '../state/local_books.dart';
import '../state/add_books.dart';
import 'start_screen.dart';
import '../state/upload_manager.dart';
import '../storage/stores.dart';
import '../logic/history.dart';
import '../logic/library_cache.dart';
import '../logic/library_view.dart';
import '../player/left_off_text.dart' show phoneProgress;
import '../player/logic/sync_decision.dart' show parseDesktopTime;
import '../player/player_entry.dart';
import '../player/player_host.dart' show PlayerHost;
import '../player/player_store.dart' show SavedPosition;
import '../state/chunk_downloader.dart' show BookDownloader;
import '../widgets/connection_banner.dart';
import '../widgets/cover.dart';
import '../storage/download.dart';
import '../widgets/doc_card.dart';
import '../widgets/error_state.dart';
import '../widgets/prepare_sheet.dart';
import '../widgets/skeleton.dart';
import 'book_menu.dart';
import 'home_shell.dart'
    show homeTab, kDownloadsTab, kLibraryTab, librarySelecting;

class LibraryScreen extends StatefulWidget {
  const LibraryScreen({super.key});
  @override
  State<LibraryScreen> createState() => _LibraryScreenState();
}

class _LibraryScreenState extends State<LibraryScreen> {
  List<DocSummary>? _docs;
  String? _error;
  bool _loading = false;
  int _seenVersion = -1;
  bool _wasConnected = false;
  bool _searching = false;
  String _query = '';
  LibrarySort _sort = LibrarySort.recent;
  List<PhoneCollection> _collections = const [];
  String? _shelf;

  /// The computer's preparation queue (for the cards' "Up next · #2" and the
  /// book menu's Prepare next / Remove from queue); null until read, or on
  /// a desktop too old to share it.
  DesktopQueue? _queue;
  Timer? _queueTimer;

  /// The last filtered and sorted lists, and what they were made from.
  ({int key, List<DocSummary> inView, List<DocSummary> shown})? _memo;

  /// The books the Library works with (see [_sections]) and their inputs.
  ({int key, List<DocSummary> docs})? _docsMemo;

  /// Selection mode (long-press a book, or the Select action): taps toggle
  /// books instead of opening them, and the app bar offers Prepare on
  /// computer (choose the voice model and voice) and Download.
  bool _selecting = false;
  final Set<String> _selected = {};

  /// The books the grid shows right now, for Select all.
  List<DocSummary> _shown = const [];
  final _scroll = ScrollController();
  final _searchCtl = TextEditingController();

  @override
  void dispose() {
    librarySelecting.value = false;
    _queueTimer?.cancel();
    _scroll.dispose();
    _searchCtl.dispose();
    super.dispose();
  }

  void _toggleSearch() => setState(() {
    _searching = !_searching;
    if (!_searching) {
      _query = '';
      _searchCtl.clear();
    }
  });

  /// Tapping a book opens it in the player, paused where you left off: the
  /// downloaded file when there is one, else what is saved plus streaming,
  /// else a stream while connected.
  /// There is no separate book page; downloads and other formats live in the
  /// player's menu. A book that cannot play says why.
  Future<void> _resume(Deps deps, DocSummary d) async {
    if (LocalBooks.owns(d.id)) return _openLocal(deps, d);
    final dl = _downloadFor(deps, d.id);
    if (deps.player != null) {
      if (dl != null) return openPlayer(context, dl, autoplay: false);
      if (deps.app.isConnected && d.isReady) {
        try {
          return await openStreamPlayer(context, d, autoplay: false);
        } catch (e) {
          deps.app.noteTransportError(e);
          if (!mounted) return;
          ScaffoldMessenger.of(context).showSnackBar(
            const SnackBar(content: Text('Could not start streaming')),
          );
          return;
        }
      }
    }
    if (deps.player != null && dl == null) {
      // Out of the computer's reach: some chapters are better than nothing.
      final some = deps.downloads.chaptersFile(d.id);
      final parts = deps.downloads.books[d.id];
      if (some != null && !(parts?.hasPlayable ?? false)) {
        return openPlayer(context, some, autoplay: false);
      }
    }
    if (deps.player != null && dl == null && d.isReady) {
      final saved = deps.downloads.books[d.id];
      final hasAudio = saved != null && saved.hasPlayable;
      final phone = !hasAudio && _phoneCanRead(deps, d.id);
      if (phone && !await _hasPhoneVoice(deps, d)) return;
      if (!mounted) return;
      if (!hasAudio && !phone) {
        // Not on this phone and the computer is out of reach: say so rather
        // than opening a player that can only spin.
        ScaffoldMessenger.of(context)
          ..hideCurrentSnackBar()
          ..showSnackBar(
            const SnackBar(
              content: Text(
                'Not downloaded — connect to your computer to listen',
              ),
              persist: false,
            ),
          );
        return;
      }
      try {
        return await openStreamPlayer(context, d, autoplay: false);
      } catch (e) {
        deps.app.noteTransportError(e);
        return;
      }
    }
    _cannotPlay(deps, d);
  }

  /// Whether the phone has a voice for [d]; says so when it hasn't.
  Future<bool> _hasPhoneVoice(Deps deps, DocSummary d) async {
    final voices = deps.player!.phoneVoices!;
    await voices.load();
    final language = d.language ?? deps.downloads.texts.doc(d.id)?.language;
    final problem = voices.problemFor(language);
    if (problem == null || !mounted) return problem == null;
    ScaffoldMessenger.of(context)
      ..hideCurrentSnackBar()
      ..showSnackBar(
        SnackBar(
          key: const Key('no-phone-voice'),
          persist: false,
          content: Text(problem.message(language)),
          action: SnackBarAction(
            label: 'Voices',
            onPressed: () => unawaited(voices.openSettings()),
          ),
        ),
      );
    return false;
  }

  // ---- the phone's own books -----------------------------------------------

  ({List<DocSummary>? docs, List<DocSummary> local, List<DocSummary> all})?
  _allMemo;

  /// The computer's books and the phone's own.
  List<DocSummary>? _allDocs(Deps deps) {
    final docs = _docs, local = deps.downloads.local.docs;
    if (local.isEmpty) return docs;
    final memo = _allMemo;
    if (memo != null &&
        identical(memo.docs, docs) &&
        identical(memo.local, local)) {
      return memo.all;
    }
    final all = [...local, ...?docs];
    _allMemo = (docs: docs, local: local, all: all);
    return all;
  }

  Future<void> _openLocal(Deps deps, DocSummary d) async {
    if (deps.player?.phoneVoices == null) return;
    if (!await _hasPhoneVoice(deps, d) || !mounted) return;
    await openStreamPlayer(context, d, autoplay: false);
  }

  /// How far reading each waiting file has come (by [UploadItem.id]).
  final _reading = <String, double>{};

  /// "Read on this phone": reads a waiting EPUB here and opens it. It stays
  /// in the list, so the computer still gets it.
  Future<void> _readHere(Deps deps, UploadItem i) async {
    if (_reading.containsKey(i.id)) return;
    setState(() => _reading[i.id] = 0);
    DocSummary? doc;
    try {
      doc = await deps.downloads.local.add(
        i.path,
        filename: i.name,
        onProgress: (v) {
          if (mounted && _reading.containsKey(i.id)) {
            setState(() => _reading[i.id] = v);
          }
        },
      );
    } on EpubProblem catch (e) {
      if (mounted) _say(e.message);
    } finally {
      if (mounted) setState(() => _reading.remove(i.id));
    }
    // Not over something else that was opened meanwhile.
    if (doc == null || !mounted) return;
    if (ModalRoute.of(context)?.isCurrent != true ||
        homeTab.value != kLibraryTab) {
      return;
    }
    await _openLocal(deps, doc);
  }

  Future<void> _localMenu(Deps deps, DocSummary d) async {
    final a = await showLocalBookMenu(context, d, canSend: deps.app.isPaired);
    if (a == null || !mounted) return;
    switch (a) {
      case LocalBookAction.send:
        final problem = await deps.uploads.enqueue(
          deps.downloads.local.epubFile(d.id).path,
          name: d.filename,
          mime: BookFormat.epub.mime,
          opened: true,
        );
        if (mounted) _say(problem ?? deps.uploads.addedMessage([d.filename]));
      case LocalBookAction.remove:
        if (!await confirmRemoveLocalBook(context, d)) return;
        final host = deps.player;
        final preview = host?.preview;
        if (preview?.download.docId == d.id) await host!.dropPreview(preview!);
        if (host?.current?.download.docId == d.id) await host!.close();
        host?.bookmarks?.removeBook(d.id);
        await host?.store.removePosition(PlayerHost.streamId(d.id));
        await deps.downloads.local.remove(d.id);
        if (mounted) _say('Removed from this phone');
    }
  }

  void _cannotPlay(Deps deps, DocSummary d) {
    final failed = d.status == 'error' || d.status == 'failed';
    ScaffoldMessenger.of(context)
      ..hideCurrentSnackBar()
      ..showSnackBar(
        SnackBar(
          key: const Key('cannot-play'),
          persist: false,
          content: Text(
            failed
                ? 'This book could not be prepared on your computer'
                : !d.isReady
                ? 'Still being prepared on your computer'
                : !deps.app.isConnected
                ? 'Not downloaded — connect to your computer to listen'
                : 'Could not start this book',
          ),
        ),
      );
  }

  /// Selection mode downloads books, so it needs the computer.
  bool get _canSelect => Deps.of(context).app.isConnected;

  void _startSelecting([String? docId]) {
    setState(() {
      _selecting = true;
      if (docId != null) _selected.add(docId);
    });
    librarySelecting.value = true;
  }

  void _exitSelecting() {
    setState(() {
      _selecting = false;
      _selected.clear();
    });
    librarySelecting.value = false;
  }

  void _toggle(String docId) => setState(() {
    if (!_selected.remove(docId)) _selected.add(docId);
  });

  /// Selects every book in view, or clears the selection when they all are.
  void _toggleAll() => setState(() {
    final ids = _shown.map((d) => d.id);
    if (_shown.isNotEmpty && ids.every(_selected.contains)) {
      _selected.removeAll(ids);
    } else {
      _selected.addAll(ids);
    }
  });

  /// Whether [docId] is on this phone already, or on its way.
  bool _onPhone(Deps deps, String docId) {
    if (_downloadFor(deps, docId) != null) return true;
    final b = deps.downloads.books[docId];
    return b != null && (b.isComplete || !deps.downloads.isPaused(docId));
  }

  /// "Prepare on computer" in selection mode: the desktop's Prepare dialog
  /// (voice model and voice, with how long each model takes) for every
  /// selected book the computer has finished importing.
  Future<void> _prepareSelected(Deps deps) async {
    final ready = [
      for (final d in _docs ?? const <DocSummary>[])
        if (_selected.contains(d.id) && d.isReady) d,
    ];
    final messenger = ScaffoldMessenger.of(context);
    if (ready.isEmpty) {
      messenger
        ..hideCurrentSnackBar()
        ..showSnackBar(
          const SnackBar(
            content: Text('None of these books is ready to prepare yet'),
            persist: false,
          ),
        );
      return;
    }
    final choice = await showPrepareSheet(context, ready);
    if (choice == null || !mounted) return;
    _exitSelecting();
    await _afterPrepare(deps, ready, choice);
  }

  /// After the Prepare sheet: start the downloads it asked for (books
  /// already on this phone are left alone), reload the library (the voices
  /// may have changed) and say what happens now.
  Future<void> _afterPrepare(
    Deps deps,
    List<DocSummary> docs,
    PrepareChoice choice,
  ) async {
    var downloading = 0, here = 0;
    if (choice.download) {
      for (final d in docs) {
        if (_onPhone(deps, d.id)) {
          here++;
        } else {
          await deps.downloads.startBook(d);
          downloading++;
        }
      }
    }
    if (!mounted) return;
    unawaited(_load());
    String books(int n) => n == 1 ? '1 book' : '$n books';
    final n = choice.count;
    final parts = [
      downloading > 0
          ? 'Preparing and downloading ${books(n)}'
          : 'Preparing ${books(n)} on your computer',
      if (here > 0) '$here already on this phone',
    ];
    _say(
      parts.join(' · '),
      action: SnackBarAction(
        label: 'View',
        onPressed: () => homeTab.value = kDownloadsTab,
      ),
    );
  }

  /// Whether the phone voice can read [docId] without the computer (its text
  /// is here and the phone voice is on).
  bool _phoneCanRead(Deps deps, String docId) {
    final voices = deps.player?.phoneVoices;
    return voices != null &&
        voices.mode != PhoneVoiceMode.off &&
        deps.downloads.texts.has(docId);
  }

  /// Whether (some of) [docId] plays without the computer: a downloaded
  /// file, or parts saved on the phone.
  bool _playsOffline(Deps deps, String docId) =>
      LocalBooks.owns(docId) ||
      _downloadFor(deps, docId) != null ||
      deps.downloads.chaptersFile(docId) != null ||
      (deps.downloads.books[docId]?.hasPlayable ?? false);

  Set<String> get _queuedIds => {
    for (final i in _queue?.items ?? const <DesktopQueueItem>[]) i.docId,
  };

  Widget _tile(DocSummary d, {bool showSeries = false}) =>
      LocalBooks.owns(d.id) ? _localTile(d) : _computerTile(d, showSeries);

  Widget _localTile(DocSummary d) {
    final deps = Deps.of(context);
    void menu() => unawaited(_localMenu(deps, d));
    return DocCard(
      doc: d,
      onPhone: true,
      status: d.startedOnPhone ? null : 'Only on this phone',
      onMore: _selecting ? null : menu,
      // Selecting is for what the computer can do with a book.
      onTap: _selecting
          ? () => _say('This book is only on this phone')
          : () => _resume(deps, d),
      longPressHint: 'show the menu',
      onLongPress: _selecting ? null : menu,
    );
  }

  Widget _computerTile(DocSummary d, bool showSeries) => DocCard(
    doc: d,
    showSeries: showSeries,
    onPhone: _playsOffline(Deps.of(context), d.id),
    status: queueStatus(
      _queue?.itemFor(d.id),
      paused: (_queue?.paused ?? false) || (_queue?.downloadsPaused ?? false),
    ),
    onMore: _selecting ? null : () => _bookMenu(Deps.of(context), d),
    selected: _selecting ? _selected.contains(d.id) : null,
    onTap: _selecting
        ? () => _toggle(d.id)
        : () => _resume(Deps.of(context), d),
    onLongPress: _selecting
        ? () => _toggle(d.id)
        : _canSelect
        ? () => _startSelecting(d.id)
        : null,
  );

  /// Offline with nothing loaded yet: the library as last seen, else the
  /// books saved on this phone.
  void _loadCached(Deps deps) {
    final cached = decodeLibraryCache(deps.app.desktopStore.cachedLibrary);
    if (cached != null) {
      _docs = cached.docs;
      _collections = cached.collections;
      return;
    }
    final seen = <String>{};
    final books = <({String id, String title})>[
      for (final d in deps.downloads.downloads)
        if (seen.add(d.docId)) (id: d.docId, title: d.docTitle),
      for (final b in deps.downloads.books.values)
        if (seen.add(b.docId)) (id: b.docId, title: b.title),
    ];
    if (books.isNotEmpty) _docs = docsOnPhone(books);
  }

  Future<void> _load() async {
    final deps = Deps.of(context);
    final app = deps.app;
    if (_loading) return;
    if (!app.isConnected) {
      // Pull-to-refresh while disconnected: try to reconnect first.
      await app.reconnect();
      if (!app.isConnected) return;
    }
    _loading = true;
    try {
      final docs = await app.api!.listDocs();
      // A book saved here whose voice changed on the computer comes again.
      unawaited(deps.downloads.noteLibrary(docs));
      // Collections are optional: an older desktop has no such route.
      var collections = _collections;
      try {
        collections = await app.api!.listCollections();
      } catch (_) {}
      await _loadQueue();
      // Kept for when the computer is out of reach.
      await app.desktopStore.saveCachedLibrary(
        encodeLibraryCache(docs, collections),
      );
      if (mounted) {
        setState(() {
          _docs = docs;
          _collections = collections;
          _error = null;
        });
      }
    } catch (e) {
      app.noteTransportError(e);
      if (mounted) {
        setState(
          () => _error = e is ApiException
              ? computerErrorText
              : 'Make sure Kotoba is open on your computer.',
        );
      }
    } finally {
      _loading = false;
    }
  }

  /// Reads the computer's preparation queue; while books are in it, again
  /// every 10 s for as long as the Library is in view (the cards' "Preparing
  /// 40%" moves on).
  Future<void> _loadQueue() async {
    _queueTimer?.cancel();
    _queueTimer = null;
    final api = Deps.of(context).app.api;
    if (api == null) return;
    DesktopQueue? q;
    try {
      q = await api.desktopQueue();
    } catch (_) {
      // An older desktop has no queue to share: the cards just don't say.
    }
    if (!mounted) return;
    setState(() => _queue = q);
    if (q != null && q.items.isNotEmpty) {
      _queueTimer = Timer(const Duration(seconds: 10), () {
        if (!mounted) return;
        final app = Deps.of(context).app;
        if (app.isConnected && homeTab.value == kLibraryTab) {
          unawaited(_loadQueue());
        } else {
          // Picked up again by the next library load.
          _queueTimer = null;
        }
      });
    }
  }

  void _say(String text, {SnackBarAction? action}) {
    ScaffoldMessenger.of(context)
      ..hideCurrentSnackBar()
      ..showSnackBar(
        SnackBar(content: Text(text), action: action, persist: false),
      );
  }

  static const _noComputer =
      "Couldn't reach your computer. Check that Kotoba is open.";

  /// The book menu (the "⋯" under a cover): the desktop card's menu.
  Future<void> _bookMenu(Deps deps, DocSummary d) async {
    final q = _queue?.itemFor(d.id);
    final a = await showBookMenu(
      context,
      d,
      connected: deps.app.isConnected,
      queued: q,
      prepared: isPrepared(d, queued: _queuedIds),
      onPhone: _onPhone(deps, d.id),
    );
    if (a == null || !mounted) return;
    final api = deps.app.api;
    if (api == null) return;
    Future<bool> attempt(Future<void> Function() fn) async {
      try {
        await fn();
        return true;
      } catch (e) {
        deps.app.noteTransportError(e);
        if (mounted) _say(_noComputer);
        return false;
      }
    }

    switch (a) {
      case BookMenuAction.finish:
      case BookMenuAction.unfinish:
        final finish = a == BookMenuAction.finish;
        if (!await attempt(() => api.setFinished(d.id, finish))) return;
        if (!mounted) return;
        _say(
          finish ? 'Marked as finished' : 'Marked as unfinished',
          action: SnackBarAction(
            label: 'Undo',
            onPressed: () async {
              if (await attempt(() => api.setFinished(d.id, !finish))) {
                unawaited(_load());
              }
            },
          ),
        );
      case BookMenuAction.prepare:
        final choice = await showPrepareSheet(context, [d]);
        if (choice == null || !mounted) return;
        await _afterPrepare(deps, [d], choice);
        return;
      case BookMenuAction.prepareNext:
        if (!await attempt(() => api.enqueue([d.id], position: 0))) return;
        if (mounted) _say('Moved to the front of the queue');
      case BookMenuAction.dequeue:
      case BookMenuAction.unprepare:
        if (!await attempt(() => api.dequeue(d.id))) return;
        if (mounted) {
          _say(
            a == BookMenuAction.dequeue
                ? 'Removed from the queue'
                : 'Removed from Prepared',
          );
        }
      case BookMenuAction.download:
        await deps.downloads.startBook(d);
        if (!mounted) return;
        _say(
          'Downloading to this phone',
          action: SnackBarAction(
            label: 'View',
            onPressed: () => homeTab.value = kDownloadsTab,
          ),
        );
        return;
      case BookMenuAction.collections:
        final changed = await showAddToCollectionSheet(
          context,
          api,
          docs: [d],
          collections: _collections,
        );
        if (!changed) return;
      case BookMenuAction.edit:
        final saved = await showEditDetailsSheet(context, api, d);
        if (saved == null || !mounted) return;
        _say('Details saved');
      case BookMenuAction.reextract:
        if (!await confirmReextract(context)) return;
        if (!await attempt(() => api.reextract(d.id))) return;
        if (mounted) _say('Extracting the text again on your computer');
      case BookMenuAction.delete:
        if (!await confirmDeleteBook(context, d)) return;
        if (!await attempt(() => api.deleteDoc(d.id))) return;
        if (!mounted) return;
        setState(
          () => _docs = [
            for (final x in _docs ?? const <DocSummary>[])
              if (x.id != d.id) x,
          ],
        );
        _say('Moved to the Trash on your computer');
    }
    if (mounted) unawaited(_load());
  }

  /// "Mark as finished" in selection mode.
  Future<void> _finishSelected(Deps deps) async {
    final ids = [
      for (final d in _shown)
        if (_selected.contains(d.id) && d.isReady) d.id,
    ];
    if (ids.isEmpty) return;
    try {
      for (final id in ids) {
        await deps.app.api!.setFinished(id, true);
      }
    } catch (e) {
      deps.app.noteTransportError(e);
      if (mounted) _say(_noComputer);
      unawaited(_load());
      return;
    }
    if (!mounted) return;
    _exitSelecting();
    _say(
      '${ids.length == 1 ? '1 book' : '${ids.length} books'} marked as finished',
    );
    unawaited(_load());
  }

  /// Selection mode's More: Mark as unfinished, Remove from queue,
  /// Re-extract text and Delete for every selected book.
  Future<void> _moreSelected(Deps deps) async {
    final api = deps.app.api;
    if (api == null) return;
    final docs = [
      for (final d in _shown)
        if (_selected.contains(d.id)) d,
    ];
    if (docs.isEmpty) return;
    final queued = _queuedIds;
    final a = await showSelectionMore(
      context,
      count: docs.length,
      anyQueued: docs.any((d) => queued.contains(d.id)),
    );
    if (a == null || !mounted) return;
    if (a == SelectionMoreAction.delete &&
        !await confirmDeleteBooks(context, docs.length)) {
      return;
    }
    if (a == SelectionMoreAction.reextract &&
        (!mounted || !await confirmReextract(context))) {
      return;
    }
    String books(int n) => n == 1 ? '1 book' : '$n books';
    var done = 0;
    try {
      for (final d in docs) {
        switch (a) {
          case SelectionMoreAction.unfinish:
            if (!d.isReady) continue;
            await api.setFinished(d.id, false);
          case SelectionMoreAction.dequeue:
            if (!queued.contains(d.id)) continue;
            await api.dequeue(d.id);
          case SelectionMoreAction.reextract:
            if (d.status == 'extracting') continue;
            await api.reextract(d.id);
          case SelectionMoreAction.delete:
            await api.deleteDoc(d.id);
        }
        done++;
      }
    } catch (e) {
      deps.app.noteTransportError(e);
      if (mounted) _say(_noComputer);
      unawaited(_load());
      return;
    }
    if (!mounted) return;
    if (a == SelectionMoreAction.delete) {
      final gone = {for (final d in docs) d.id};
      setState(
        () => _docs = [
          for (final x in _docs ?? const <DocSummary>[])
            if (!gone.contains(x.id)) x,
        ],
      );
    }
    _exitSelecting();
    _say(switch (a) {
      SelectionMoreAction.unfinish => '${books(done)} marked as unfinished',
      SelectionMoreAction.dequeue => '${books(done)} removed from the queue',
      SelectionMoreAction.reextract =>
        'Extracting the text of ${books(done)} again on your computer',
      SelectionMoreAction.delete =>
        '${books(done)} moved to the Trash on your computer',
    });
    unawaited(_load());
  }

  /// "Add to collection…" in selection mode.
  Future<void> _collectSelected(Deps deps) async {
    final docs = [
      for (final d in _shown)
        if (_selected.contains(d.id)) d,
    ];
    if (docs.isEmpty) return;
    String? to;
    final changed = await showAddToCollectionSheet(
      context,
      deps.app.api!,
      docs: docs,
      collections: _collections,
      onAdded: (name) => to = name,
    );
    if (!mounted) return;
    if (to != null) {
      _exitSelecting();
      final n = docs.length;
      _say('${n == 1 ? '1 book' : '$n books'} added to $to');
    }
    if (changed) unawaited(_load());
  }

  Future<void> _manageCollections(Deps deps) async {
    final api = deps.app.api;
    if (api == null) return;
    if (await showManageCollectionsSheet(context, api, _collections)) {
      if (mounted) unawaited(_load());
    }
  }

  Future<void> _pick() async {
    final deps = Deps.of(context);
    final said = await pickBooks(deps.uploads, deps.downloads.local);
    if (said != null) showAppMessage(said);
  }

  /// The file of the whole book; one with some chapters doesn't count.
  Download? _downloadFor(Deps deps, String docId) =>
      deps.downloads.bookFile(docId);

  /// The phone's newest saved listening position per doc: downloaded files
  /// (by export) and books saved part by part (`stream-<doc>`).
  Map<String, _PhoneListening> _phoneListening(Deps deps) {
    final store = deps.player?.store;
    final out = <String, _PhoneListening>{};
    if (store == null) return out;
    void take(Download d, BookDownloader? parts) {
      final p = store.position(d.exportId);
      if (p == null || p.ms <= 0) return;
      final had = out[d.docId];
      if (had == null || p.updatedAt.isAfter(had.position.updatedAt)) {
        out[d.docId] = (download: d, position: p, parts: parts);
      }
    }

    for (final d in deps.downloads.downloads) {
      take(d, null);
    }
    for (final b in deps.downloads.books.values) {
      take(
        Download(
          exportId: PlayerHost.streamId(b.docId),
          docId: b.docId,
          docTitle: '',
          format: 'stream',
          filename: '',
          path: '',
          sizeBytes: 0,
          downloadedAt: DateTime.fromMillisecondsSinceEpoch(0),
        ),
        b,
      );
    }
    for (final d in deps.downloads.local.docs) {
      take(streamDownloadFor(d), null);
    }
    return out;
  }

  /// How far the phone has listened into each book (0-1), worked out from
  /// the timelines on the phone; filled in by [_loadPhoneProgress].
  Map<String, double> _phoneProgress = const {};
  int? _phoneProgressKey;

  Future<void> _loadPhoneProgress(
    Map<String, _PhoneListening> listening,
    int key,
  ) async {
    final out = <String, double>{};
    final local = Deps.of(context).downloads.local;
    for (final MapEntry(key: id, value: l) in listening.entries) {
      try {
        final f = LocalBooks.owns(id)
            ? local.progressAt(id, l.position.sentenceId)
            : await phoneProgress(l.download, l.position, parts: l.parts);
        if (f != null) out[id] = f;
      } catch (_) {
        // No timeline: the book just shows "In progress".
      }
    }
    if (!mounted || _phoneProgressKey != key) return;
    setState(() => _phoneProgress = out);
  }

  /// [docs] with the phone's own listening folded in. A book listened to
  /// here reads as started, with the phone's percentage, when the phone's
  /// position is the newer one: the desktop has no history for it, its
  /// history is older, or (offline) it has no time to compare.
  List<DocSummary> _withPhoneListening(
    List<DocSummary> docs,
    Map<String, _PhoneListening> phone, {
    required bool offline,
  }) {
    if (phone.isEmpty) return docs;
    return [
      for (final d in docs)
        switch (phone[d.id]) {
          null => d,
          final l when _phoneIsNewer(d, l.position.updatedAt, offline) =>
            d.withPhoneListening(progress: _phoneProgress[d.id]),
          _ => d,
        },
    ];
  }

  static bool _phoneIsNewer(DocSummary d, DateTime phone, bool offline) {
    if (!hasDesktopHistory(d)) return true;
    final desk = parseDesktopTime(d.lastActiveAt);
    return desk == null ? offline : phone.isAfter(desk);
  }

  static int _columns(double width) =>
      width < 600 ? 3 : (width / 160).floor().clamp(4, 8);

  /// The selected shelf, or null when it is gone (a collection deleted on
  /// the desktop). Offline every shelf holds only books on this phone, so
  /// "On this phone" is the same as "All" there.
  String? _activeShelf(Deps deps) {
    final s = _shelf;
    if (s == shelfOnPhone && !deps.app.isConnected) return null;
    if (s != null &&
        s.startsWith('c:') &&
        !_collections.any((c) => collectionShelf(c.id) == s)) {
      return null;
    }
    return s;
  }

  bool get _grouped =>
      _sort == LibrarySort.author || _sort == LibrarySort.series;

  /// A grid of [count] cells, each built only when it scrolls into view.
  Widget _grid(
    BuildContext context,
    int count,
    Widget Function(int i, double w) cell,
  ) {
    return SliverPadding(
      padding: const EdgeInsets.fromLTRB(16, 4, 16, 16),
      sliver: SliverLayoutBuilder(
        builder: (context, c) {
          final cols = _columns(c.crossAxisExtent + 32);
          const gap = 12.0;
          final w = (c.crossAxisExtent - gap * (cols - 1)) / cols;
          return SliverGrid(
            gridDelegate: SliverGridDelegateWithFixedCrossAxisCount(
              crossAxisCount: cols,
              mainAxisSpacing: 16,
              crossAxisSpacing: gap,
              mainAxisExtent: DocCard.extentFor(context, w),
            ),
            delegate: SliverChildBuilderDelegate(
              (context, i) => cell(i, w),
              childCount: count,
            ),
          );
        },
      ),
    );
  }

  List<Widget> _sections(Deps deps, List<DocSummary> all) {
    final listening = _phoneListening(deps);
    final phone = {
      for (final MapEntry(:key, :value) in listening.entries)
        key: value.position.updatedAt,
    };
    final searching = _query.trim().isNotEmpty;
    final shelf = _activeShelf(deps);
    final offline = !deps.app.isConnected;
    final onPhone = {
      for (final d in all)
        if (_playsOffline(deps, d.id)) d.id,
    };
    final readable = {
      if (offline)
        for (final d in all)
          if (_phoneCanRead(deps, d.id)) d.id,
    };
    final phoneKey = Object.hashAllUnordered([
      for (final e in phone.entries) Object.hash(e.key, e.value),
    ]);
    // The phone's percentages load in the background (timelines from disk);
    // the Library rebuilds with them.
    if (_phoneProgressKey != phoneKey) {
      _phoneProgressKey = phoneKey;
      if (listening.isEmpty) {
        _phoneProgress = const {};
      } else {
        // Never during this build: a load can finish without waiting.
        Future.microtask(() => _loadPhoneProgress(listening, phoneKey));
      }
    }
    // Offline the Library is the books that play: every shelf, count,
    // search and the Continue row see only those. Online it is everything.
    // Either way, listening on this phone counts as started.
    final docsKey = Object.hash(
      identityHashCode(all),
      offline,
      Object.hashAllUnordered(onPhone),
      Object.hashAllUnordered(readable),
      phoneKey,
      identityHashCode(_phoneProgress),
    );
    final docsMemo = _docsMemo;
    final List<DocSummary> docs;
    if (docsMemo != null && docsMemo.key == docsKey) {
      docs = docsMemo.docs;
    } else {
      docs = _withPhoneListening(
        offline
            ? [
                for (final d in all)
                  if (onPhone.contains(d.id) || readable.contains(d.id)) d,
              ]
            : all,
        listening,
        offline: offline,
      );
      _docsMemo = (key: docsKey, docs: docs);
    }
    // Filtering and sorting a big library is redone only when an input
    // changed (a rebuild for the selection or a player tick reuses it).
    final key = Object.hashAll([
      docsKey,
      shelf,
      _query,
      _sort,
      Object.hashAllUnordered(_queuedIds),
    ]);
    final memo = _memo;
    final List<DocSummary> inView, shown;
    if (memo != null && memo.key == key) {
      (inView, shown) = (memo.inView, memo.shown);
    } else {
      inView = filterShelf(docs, shelf, onPhone: onPhone, queued: _queuedIds);
      shown = sortDocs(filterDocs(inView, _query), _sort, phoneTimes: phone);
      _memo = (key: key, inView: inView, shown: shown);
    }
    _shown = [
      for (final d in shown)
        if (!LocalBooks.owns(d.id)) d,
    ];
    final cont = searching || shelf != null || _selecting
        ? const <DocSummary>[]
        : continueDocs(docs, phoneTimes: phone, limit: 10);
    if (searching && shown.isEmpty) {
      return [
        SliverToBoxAdapter(
          child: Padding(
            padding: const EdgeInsets.all(48),
            child: Center(
              child: Text(
                offline
                    ? 'No books on this phone match "${_query.trim()}".'
                    : 'No books match "${_query.trim()}".',
                key: const Key('no-matches'),
                textAlign: TextAlign.center,
              ),
            ),
          ),
        ),
      ];
    }
    return [
      if (offline && deps.app.isPaired)
        const SliverToBoxAdapter(child: OfflineStrip()),
      SliverToBoxAdapter(
        child: _ShelfChips(
          docs: docs,
          collections: _collections,
          // Offline "All" already is "On this phone": no chip of its own.
          onPhone: offline ? const {} : onPhone,
          queued: _queuedIds,
          value: shelf,
          onChanged: (v) => setState(() => _shelf = v),
          onManage: offline ? null : () => _manageCollections(deps),
        ),
      ),
      if (shelf != null && inView.isEmpty)
        const SliverToBoxAdapter(
          child: Padding(
            padding: EdgeInsets.all(48),
            child: Center(
              child: Text(
                'No books on this shelf.',
                key: Key('empty-shelf'),
                textAlign: TextAlign.center,
              ),
            ),
          ),
        ),
      if (cont.isNotEmpty) ...[
        const SliverToBoxAdapter(child: _SectionHeader('Continue')),
        SliverToBoxAdapter(
          child: _ContinueRail(
            docs: cont,
            onTap: (d) => _resume(deps, d),
            onLongPress: (d) => LocalBooks.owns(d.id)
                ? unawaited(_localMenu(deps, d))
                : _canSelect
                ? _startSelecting(d.id)
                : null,
          ),
        ),
        SliverToBoxAdapter(
          child: _SectionHeader('All books', trailing: '${docs.length}'),
        ),
      ],
      if (_grouped)
        for (final g in groupDocs(shown, _sort)) ...[
          SliverToBoxAdapter(
            child: _SectionHeader(g.heading, trailing: '${g.docs.length}'),
          ),
          _grid(
            context,
            g.docs.length,
            (i, _) => _tile(g.docs[i], showSeries: true),
          ),
        ]
      else
        _grid(context, shown.length, (i, _) => _tile(shown[i])),
    ];
  }

  /// Placeholder grid shaped like the library while it loads.
  Widget _skeleton() => SliverMainAxisGroup(
    slivers: [
      const SliverToBoxAdapter(child: _SectionHeader('All books')),
      _grid(
        context,
        9,
        (_, w) => Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            SkeletonCover(width: w),
            const SizedBox(height: 8),
            SkeletonLine(width: w * 0.85, height: 14),
            const SizedBox(height: 6),
            SkeletonLine(width: w * 0.5),
          ],
        ),
      ),
    ],
  );

  @override
  Widget build(BuildContext context) {
    final deps = Deps.of(context);
    return ListenableBuilder(
      // Not the download manager itself: it ticks with every saved part,
      // and this (hidden, in an IndexedStack) tab would rebuild each time.
      // The tab coming into view and the player opening or closing pick
      // up where the phone has listened since (positions are saved every
      // few seconds, too often to rebuild on).
      listenable: Listenable.merge([
        deps.app,
        deps.uploads,
        deps.downloads.phoneBooks,
        deps.downloads.local,
        homeTab,
        ?deps.player,
        ?deps.player?.phoneVoices,
      ]),
      builder: (context, _) {
        final app = deps.app;
        if (_docs == null && !app.isConnected) _loadCached(deps);
        // Reload on (re)connect and after uploads finish.
        if ((app.isConnected && !_wasConnected) ||
            app.libraryVersion != _seenVersion) {
          _seenVersion = app.libraryVersion;
          if (app.isConnected) {
            WidgetsBinding.instance.addPostFrameCallback((_) => _load());
          }
        }
        // Lost the computer while selecting: nothing to download now.
        if (_selecting && !app.isConnected) {
          WidgetsBinding.instance.addPostFrameCallback((_) {
            if (mounted && _selecting) _exitSelecting();
          });
        }
        _wasConnected = app.isConnected;
        final uploads = deps.uploads.items;
        final docs = _allDocs(deps);
        final cs = Theme.of(context).colorScheme;
        final size = MediaQuery.sizeOf(context);
        final actions = <Widget>[
          // Below 360dp the computer's name would push the actions off.
          if (!_searching) ConnectionDot(showName: size.width >= 360),
          // Selecting is for downloading, which needs the computer.
          if (!_searching && app.isConnected && (docs?.isNotEmpty ?? false))
            IconButton(
              key: const Key('select-button'),
              tooltip: 'Select books',
              icon: const Icon(Icons.checklist_rounded),
              onPressed: _startSelecting,
            ),
          if (!_searching)
            IconButton(
              key: const Key('send-book'),
              tooltip: app.isPaired ? 'Send a book' : 'Add a book',
              icon: Icon(
                app.isPaired ? Icons.upload_file_rounded : Icons.add_rounded,
              ),
              onPressed: _pick,
            ),
          IconButton(
            key: const Key('search-button'),
            tooltip: _searching ? 'Close search' : 'Search',
            icon: Icon(_searching ? Icons.close_rounded : Icons.search_rounded),
            onPressed: _toggleSearch,
          ),
          PopupMenuButton<LibrarySort>(
            key: const Key('sort-button'),
            tooltip: 'Sort',
            icon: const Icon(Icons.sort_rounded),
            initialValue: _sort,
            onSelected: (v) => setState(() => _sort = v),
            itemBuilder: (_) => [
              for (final v in LibrarySort.values)
                CheckedPopupMenuItem(
                  key: Key('sort-${v.name}'),
                  value: v,
                  checked: v == _sort,
                  child: Text(v.label),
                ),
            ],
          ),
        ];
        // Built before the app bar: it sets `_shown`, which Select all reads.
        final sections = docs == null || docs.isEmpty
            ? const <Widget>[]
            : _sections(deps, docs);
        if (sections.isEmpty) _shown = const [];
        final n = _selected.length;
        final allSelected =
            _shown.isNotEmpty && _shown.every((d) => _selected.contains(d.id));
        final Widget bar = _selecting
            ? SliverAppBar(
                key: const Key('selection-bar'),
                pinned: true,
                leading: IconButton(
                  key: const Key('selection-close'),
                  tooltip: 'Cancel',
                  icon: const Icon(Icons.close_rounded),
                  onPressed: _exitSelecting,
                ),
                title: Semantics(
                  liveRegion: true,
                  child: Text(n == 0 ? 'Select books' : '$n selected'),
                ),
                actions: [
                  IconButton(
                    key: const Key('select-all'),
                    tooltip: allSelected ? 'Select none' : 'Select all',
                    icon: Icon(
                      allSelected
                          ? Icons.deselect_rounded
                          : Icons.select_all_rounded,
                    ),
                    onPressed: _toggleAll,
                  ),
                ],
              )
            : _searching
            ? SliverAppBar(
                pinned: true,
                title: TextField(
                  key: const Key('search-field'),
                  controller: _searchCtl,
                  autofocus: true,
                  textInputAction: TextInputAction.search,
                  decoration: const InputDecoration(
                    hintText: 'Search your books',
                    border: InputBorder.none,
                  ),
                  onChanged: (v) => setState(() => _query = v),
                ),
                actions: actions,
              )
            // The large title takes 152dp: on a short (landscape) screen a
            // small bar leaves the room to the books.
            : size.height < 480
            ? SliverAppBar(
                pinned: true,
                title: const Text('Library'),
                actions: actions,
              )
            : SliverAppBar.large(
                pinned: true,
                title: const Text('Library'),
                actions: actions,
              );
        // Offline only the books on this phone are shown; with none, say so.
        final unreachable =
            !app.isConnected &&
            app.status != ConnStatus.connecting &&
            (docs == null ||
                !docs.any(
                  (d) => _playsOffline(deps, d.id) || _phoneCanRead(deps, d.id),
                ));
        return PopScope(
          // Back leaves selection mode, then closes search, then the app.
          canPop: !_selecting && !_searching,
          onPopInvokedWithResult: (didPop, _) {
            if (didPop) return;
            if (_selecting) {
              _exitSelecting();
            } else if (_searching) {
              _toggleSearch();
            }
          },
          child: Scaffold(
            bottomNavigationBar: _selecting
                ? _SelectionActions(
                    enabled: n > 0,
                    onPrepare: () => _prepareSelected(deps),
                    onMore: () => _moreSelected(deps),
                    onCollection: () => _collectSelected(deps),
                    onFinished: () => _finishSelected(deps),
                  )
                : null,
            body: RefreshIndicator(
              onRefresh: _load,
              child: CustomScrollView(
                controller: _scroll,
                physics: const AlwaysScrollableScrollPhysics(),
                slivers: [
                  bar,
                  if (uploads.isNotEmpty)
                    SliverToBoxAdapter(
                      child: _UploadsCard(
                        deps.uploads,
                        reading: _reading,
                        onRead: deps.player?.phoneVoices == null
                            ? null
                            : (i) => unawaited(_readHere(deps, i)),
                      ),
                    ),
                  if (_error != null && docs != null)
                    SliverToBoxAdapter(
                      child: ListTile(
                        leading: Icon(
                          Icons.error_outline_rounded,
                          color: cs.error,
                        ),
                        title: Text(_error!),
                        trailing: TextButton(
                          onPressed: _load,
                          child: const Text('Try again'),
                        ),
                      ),
                    ),
                  if (!app.isPaired)
                    SliverToBoxAdapter(
                      child: ValueListenableBuilder(
                        valueListenable: deps.downloads.local.importing,
                        builder: (context, now, _) =>
                            now == null || _reading.isNotEmpty
                            ? const SizedBox.shrink()
                            : Padding(
                                padding: const EdgeInsets.fromLTRB(
                                  16,
                                  0,
                                  16,
                                  16,
                                ),
                                child: ImportingBook(now),
                              ),
                      ),
                    ),
                  if (unreachable && !app.isPaired)
                    SliverFillRemaining(
                      hasScrollBody: false,
                      child: ErrorState(
                        key: const Key('library-no-books'),
                        icon: Icons.menu_book_outlined,
                        title: 'No books yet',
                        message:
                            "Add an EPUB and Android's own voice reads it. "
                            'Other files need Kotoba on a computer.',
                        actionLabel: 'Add a book',
                        onAction: _pick,
                        secondaryLabel: 'Pair with your computer',
                        onSecondary: () => openPairScreen(context),
                      ),
                    )
                  else if (unreachable)
                    SliverFillRemaining(
                      hasScrollBody: false,
                      child: ErrorState(
                        key: const Key('library-unreachable'),
                        icon: Icons.wifi_off_rounded,
                        title: "Can't reach Kotoba on your computer",
                        message:
                            'Make sure Kotoba is open and on the same Wi-Fi.',
                        onRetry: _load,
                        secondaryLabel: 'See downloaded books',
                        onSecondary: () => homeTab.value = kDownloadsTab,
                      ),
                    )
                  else if (docs == null && _error != null)
                    SliverFillRemaining(
                      hasScrollBody: false,
                      child: Semantics(
                        liveRegion: true,
                        child: ErrorState(
                          key: const Key('library-error'),
                          title: "Couldn't load the library",
                          message: _error!,
                          onRetry: _load,
                        ),
                      ),
                    )
                  else if (docs == null)
                    _skeleton()
                  else if (docs.isEmpty)
                    SliverFillRemaining(
                      hasScrollBody: false,
                      child: ErrorState(
                        key: const Key('library-empty'),
                        icon: Icons.menu_book_outlined,
                        title: 'No books yet',
                        message:
                            'Books you add to Kotoba on your computer show up '
                            'here. You can also send a book or document from '
                            'this phone.',
                        actionLabel: 'Send a book',
                        onAction: _pick,
                      ),
                    )
                  else
                    ...sections,
                ],
              ),
            ),
          ),
        );
      },
    );
  }
}

/// Horizontal chip row: All, the built-in smart shelves, the desktop's
/// collections. Tapping the selected chip clears it.
class _ShelfChips extends StatelessWidget {
  const _ShelfChips({
    required this.docs,
    required this.collections,
    required this.value,
    required this.onChanged,
    this.onPhone = const {},
    this.queued = const {},
    this.onManage,
  });
  final List<DocSummary> docs;
  final List<PhoneCollection> collections;

  /// Books in the computer's preparation queue (not Prepared yet).
  final Set<String> queued;

  /// "Manage" / "New collection" (online only).
  final VoidCallback? onManage;

  /// Books that play without the computer ("On this phone" when any).
  final Set<String> onPhone;
  final String? value;
  final ValueChanged<String?> onChanged;

  @override
  Widget build(BuildContext context) {
    // Every count in one pass over the books (not one filter per chip).
    final counts = <String?, int>{null: docs.length};
    final keys = [
      if (onPhone.isNotEmpty) shelfOnPhone,
      for (final (k, _) in smartShelves) k,
      for (final c in collections) collectionShelf(c.id),
    ];
    for (final d in docs) {
      for (final k in keys) {
        if (inShelf(d, k, onPhone: onPhone, queued: queued)) {
          counts[k] = (counts[k] ?? 0) + 1;
        }
      }
    }
    Widget chip(String? key, String label) {
      final n = counts[key] ?? 0;
      return Padding(
        padding: const EdgeInsets.only(right: 8),
        child: ChoiceChip(
          key: Key('shelf-${key ?? 'all'}'),
          label: Text('$label  $n'),
          selected: value == key,
          onSelected: (_) => onChanged(value == key ? null : key),
        ),
      );
    }

    return SizedBox(
      // Chips grow with the font size; so does the row. No vertical padding:
      // each chip's 48dp touch area is the row's full height.
      height: 8 + MediaQuery.textScalerOf(context).scale(40),
      child: ListView(
        key: const Key('shelf-chips'),
        scrollDirection: Axis.horizontal,
        padding: const EdgeInsets.fromLTRB(16, 0, 8, 0),
        children: [
          chip(null, 'All'),
          if (onPhone.isNotEmpty) chip(shelfOnPhone, 'On this phone'),
          for (final (key, label) in smartShelves) chip(key, label),
          for (final c in collections) chip(collectionShelf(c.id), c.name),
          if (onManage != null)
            Padding(
              padding: const EdgeInsets.only(right: 8),
              child: ActionChip(
                key: const Key('manage-collections-chip'),
                avatar: Icon(
                  collections.isEmpty ? Icons.add_rounded : Icons.edit_outlined,
                  size: 18,
                ),
                label: Text(collections.isEmpty ? 'New collection' : 'Manage'),
                onPressed: onManage,
              ),
            ),
        ],
      ),
    );
  }
}

class _SectionHeader extends StatelessWidget {
  const _SectionHeader(this.text, {this.trailing});
  final String text;
  final String? trailing;
  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    return Padding(
      padding: const EdgeInsets.fromLTRB(16, 16, 16, 8),
      child: Row(
        children: [
          Semantics(
            header: true,
            child: Text(text, style: theme.textTheme.titleMedium),
          ),
          if (trailing != null) ...[
            const SizedBox(width: 8),
            Text(
              trailing!,
              style: theme.textTheme.labelMedium?.copyWith(
                color: theme.colorScheme.onSurfaceVariant,
              ),
            ),
          ],
        ],
      ),
    );
  }
}

/// Horizontal rail of the books you were last in; a tap resumes playback.
class _ContinueRail extends StatelessWidget {
  const _ContinueRail({
    required this.docs,
    required this.onTap,
    this.onLongPress,
  });
  final List<DocSummary> docs;
  final void Function(DocSummary) onTap;

  /// Hold a book: start selecting books, with this one selected.
  final void Function(DocSummary)? onLongPress;

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final scaler = MediaQuery.textScalerOf(context);
    final titleH =
        scaler.scale(theme.textTheme.titleSmall?.fontSize ?? 14) * 1.5;
    final captionH =
        scaler.scale(theme.textTheme.bodySmall?.fontSize ?? 12) * 1.5;
    final height = 210 + 6 + 3 + 8 + titleH * 2 + 2 + captionH + 4;
    final muted = theme.textTheme.bodySmall?.copyWith(
      color: theme.colorScheme.onSurfaceVariant,
    );
    return SizedBox(
      key: const Key('continue-rail'),
      height: height,
      child: ListView.separated(
        scrollDirection: Axis.horizontal,
        padding: const EdgeInsets.symmetric(horizontal: 16),
        itemCount: docs.length,
        separatorBuilder: (_, _) => const SizedBox(width: 12),
        itemBuilder: (context, i) {
          final d = docs[i];
          final fraction = isFinished(d)
              ? 1.0
              : (d.readingProgress ?? 0).clamp(0.0, 1.0);
          return SizedBox(
            width: 140,
            child: InkWell(
              key: Key('continue-${d.id}'),
              borderRadius: BorderRadius.circular(8),
              onTap: () => onTap(d),
              onLongPress: onLongPress == null ? null : () => onLongPress!(d),
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  CoverImage(d, width: 140, height: 210, shadow: true),
                  // Under the cover, in theme colours: on the cover a light
                  // placeholder (or a pale cover) swallowed it.
                  const SizedBox(height: 6),
                  LinearProgressIndicator(
                    key: Key('continue-progress-${d.id}'),
                    value: fraction,
                    minHeight: 3,
                    borderRadius: BorderRadius.circular(2),
                  ),
                  const SizedBox(height: 8),
                  Text(
                    d.title,
                    maxLines: 2,
                    overflow: TextOverflow.ellipsis,
                    style: theme.textTheme.titleSmall,
                  ),
                  const SizedBox(height: 2),
                  // How far, in words: the bar alone is a sliver early on.
                  Text(
                    progressText(d),
                    key: Key('continue-read-${d.id}'),
                    maxLines: 1,
                    overflow: TextOverflow.ellipsis,
                    style: muted,
                  ),
                ],
              ),
            ),
          );
        },
      ),
    );
  }
}

class _UploadsCard extends StatelessWidget {
  const _UploadsCard(this.uploads, {this.reading = const {}, this.onRead});
  final UploadManager uploads;

  /// Files being read on this phone, and how far that is.
  final Map<String, double> reading;

  /// "Read on this phone"; null where nothing can read a book aloud.
  final void Function(UploadItem)? onRead;

  bool _canRead(UploadItem i) =>
      onRead != null &&
      !uploads.app.isConnected &&
      (i.status == UploadStatus.queued || i.status == UploadStatus.failed) &&
      bookFormat(i.name) == BookFormat.epub;
  @override
  Widget build(BuildContext context) {
    final items = uploads.items;
    return Card(
      child: Padding(
        padding: const EdgeInsets.all(12),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Row(
              children: [
                Expanded(
                  child: Semantics(
                    header: true,
                    child: Text(
                      uploads.app.isPaired
                          ? 'Sending to your computer'
                          : 'Waiting for a computer',
                      style: Theme.of(context).textTheme.titleSmall,
                    ),
                  ),
                ),
                if (items.any((i) => i.status == UploadStatus.done))
                  TextButton(
                    onPressed: uploads.clearFinished,
                    child: const Text('Clear done'),
                  ),
              ],
            ),
            for (final i in items) ...[
              ListTile(
                dense: true,
                contentPadding: EdgeInsets.zero,
                title: Text(
                  i.name,
                  maxLines: 1,
                  overflow: TextOverflow.ellipsis,
                ),
                subtitle: switch (i.status) {
                  UploadStatus.queued when uploads.isHeld(i) => const Text(
                    'Waiting: Kotoba on your computer is too old for this '
                    'kind of file. Update it there, and it is sent.',
                  ),
                  UploadStatus.queued when !uploads.app.isPaired => const Text(
                    'Sent once you pair with your computer',
                  ),
                  UploadStatus.queued => Text(i.error ?? 'Waiting to send'),
                  UploadStatus.uploading => LinearProgressIndicator(
                    value: i.progress,
                  ),
                  UploadStatus.done => const Text('Sent'),
                  UploadStatus.failed => Text(
                    i.error ?? "Couldn't send. Try again",
                  ),
                },
                trailing: i.status == UploadStatus.failed
                    ? Row(
                        mainAxisSize: MainAxisSize.min,
                        children: [
                          IconButton(
                            tooltip: 'Try sending again',
                            icon: const Icon(Icons.refresh_rounded),
                            onPressed: () => uploads.retry(i),
                          ),
                          IconButton(
                            tooltip: 'Remove from list',
                            icon: const Icon(Icons.close_rounded),
                            onPressed: () => uploads.remove(i),
                          ),
                        ],
                      )
                    : i.status == UploadStatus.queued
                    ? IconButton(
                        tooltip: 'Cancel sending',
                        icon: const Icon(Icons.close_rounded),
                        onPressed: () => uploads.remove(i),
                      )
                    : null,
              ),
              if (reading[i.id] case final v?)
                Padding(
                  padding: const EdgeInsets.only(bottom: 8),
                  child: LinearProgressIndicator(
                    value: v == 0 ? null : v,
                    semanticsLabel: 'Reading the book',
                  ),
                )
              else if (_canRead(i))
                TextButton.icon(
                  key: Key('read-here-${i.id}'),
                  icon: const Icon(Icons.menu_book_rounded, size: 18),
                  label: const Text('Read on this phone'),
                  onPressed: () => onRead!(i),
                ),
            ],
          ],
        ),
      ),
    );
  }
}

/// Selection mode's action bar, in the navigation bar's place: every bulk
/// action as an icon over a word (the desktop's selection bar names them
/// too), so nothing hides in an overflow menu.
class _SelectionActions extends StatelessWidget {
  const _SelectionActions({
    required this.enabled,
    required this.onPrepare,
    required this.onMore,
    required this.onCollection,
    required this.onFinished,
  });
  final bool enabled;
  final VoidCallback onPrepare;
  final VoidCallback onMore;
  final VoidCallback onCollection;
  final VoidCallback onFinished;

  @override
  Widget build(BuildContext context) {
    final cs = Theme.of(context).colorScheme;
    Widget action(
      String key,
      IconData icon,
      String label,
      String tooltip,
      VoidCallback onTap,
    ) => Expanded(
      child: Tooltip(
        message: tooltip,
        child: InkResponse(
          key: Key(key),
          onTap: enabled ? onTap : null,
          radius: 40,
          child: Semantics(
            button: true,
            enabled: enabled,
            label: tooltip,
            excludeSemantics: true,
            child: Padding(
              padding: const EdgeInsets.symmetric(vertical: 10),
              child: Column(
                mainAxisSize: MainAxisSize.min,
                children: [
                  Icon(icon, size: 24),
                  const SizedBox(height: 4),
                  Text(
                    label,
                    maxLines: 1,
                    overflow: TextOverflow.ellipsis,
                    textAlign: TextAlign.center,
                    style: Theme.of(context).textTheme.labelMedium,
                  ),
                ],
              ),
            ),
          ),
        ),
      ),
    );

    return Material(
      key: const Key('selection-actions'),
      color: cs.surfaceContainer,
      child: SafeArea(
        top: false,
        child: IconTheme.merge(
          data: IconThemeData(
            color: enabled
                ? cs.onSurface
                : cs.onSurface.withValues(alpha: 0.38),
          ),
          child: DefaultTextStyle.merge(
            style: TextStyle(
              color: enabled
                  ? cs.onSurface
                  : cs.onSurface.withValues(alpha: 0.38),
            ),
            child: Padding(
              padding: const EdgeInsets.symmetric(horizontal: 4, vertical: 2),
              child: Row(
                children: [
                  action(
                    'prepare-selected',
                    Icons.record_voice_over_outlined,
                    'Prepare',
                    'Prepare, and download to this phone',
                    onPrepare,
                  ),
                  action(
                    'selection-collection',
                    Icons.playlist_add_rounded,
                    'Collection',
                    'Add to collection',
                    onCollection,
                  ),
                  action(
                    'selection-finished',
                    Icons.check_circle_outline_rounded,
                    'Finished',
                    'Mark as finished',
                    onFinished,
                  ),
                  action(
                    'selection-more',
                    Icons.more_horiz_rounded,
                    'More',
                    'More actions',
                    onMore,
                  ),
                ],
              ),
            ),
          ),
        ),
      ),
    );
  }
}

/// A book's newest listening position on this phone, and what to read its
/// timeline from.
typedef _PhoneListening = ({
  Download download,
  SavedPosition position,
  BookDownloader? parts,
});
