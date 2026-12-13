import 'dart:async';

import 'package:file_picker/file_picker.dart';
import 'package:flutter/material.dart';

import '../app.dart';
import '../protocol/friendly_error.dart';
import '../protocol/models.dart';
import '../state/app_state.dart';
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
import 'home_shell.dart' show homeTab, kDownloadsTab;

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
    if (deps.player != null && dl == null && d.isReady) {
      final saved = deps.downloads.books[d.id];
      if (saved == null || saved.progress.saved <= 0) {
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

  void _startSelecting([String? docId]) => setState(() {
    _selecting = true;
    if (docId != null) _selected.add(docId);
  });

  void _exitSelecting() => setState(() {
    _selecting = false;
    _selected.clear();
  });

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

  /// "Download" in selection mode: saves every selected book on the phone,
  /// the same as each book's "Download to this phone". Books already
  /// here (or downloading) and books that failed to import are skipped.
  Future<void> _downloadSelected(Deps deps) async {
    final byId = {for (final d in _docs ?? const <DocSummary>[]) d.id: d};
    final messenger = ScaffoldMessenger.of(context);
    var started = 0, here = 0, broken = 0;
    for (final id in _selected.toList()) {
      final d = byId[id];
      if (d == null) continue;
      if (d.status == 'error' || d.status == 'failed') {
        broken++;
      } else if (_onPhone(deps, id)) {
        here++;
      } else {
        await deps.downloads.startBook(d);
        started++;
      }
    }
    if (!mounted) return;
    _exitSelecting();
    String books(int n) => '$n book${n == 1 ? '' : 's'}';
    final parts = [
      if (started > 0) 'Downloading ${books(started)}',
      if (here > 0)
        started > 0
            ? '$here already on this phone'
            : '${here == 1 ? 'Already' : 'All already'} on this phone',
      if (broken > 0) '$broken could not be prepared',
    ];
    messenger
      ..hideCurrentSnackBar()
      ..showSnackBar(
        SnackBar(
          content: Text(parts.join(' · ')),
          action: started > 0
              ? SnackBarAction(
                  label: 'View',
                  onPressed: () => homeTab.value = kDownloadsTab,
                )
              : null,
        ),
      );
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
    final n = await showPrepareSheet(context, ready);
    if (n == null || !mounted) return;
    _exitSelecting();
    // The books' voices may have changed.
    unawaited(_load());
    messenger
      ..hideCurrentSnackBar()
      ..showSnackBar(
        SnackBar(
          content: Text(
            'Preparing ${n == 1 ? '1 book' : '$n books'} on your computer',
          ),
          action: SnackBarAction(
            label: 'View',
            onPressed: () => homeTab.value = kDownloadsTab,
          ),
        ),
      );
  }

  /// Whether [docId] plays without the computer: a downloaded file, or
  /// parts saved on the phone.
  bool _playsOffline(Deps deps, String docId) =>
      _downloadFor(deps, docId) != null ||
      (deps.downloads.books[docId]?.progress.saved ?? 0) > 0;

  Widget _tile(DocSummary d, {bool showSeries = false}) => DocCard(
    doc: d,
    showSeries: showSeries,
    onPhone: _playsOffline(Deps.of(context), d.id),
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

  Future<void> _pick() async {
    final uploads = Deps.of(context).uploads;
    final messenger = ScaffoldMessenger.of(context);
    final res = await FilePicker.pickFiles(
      type: FileType.custom,
      allowedExtensions: const ['pdf', 'epub'],
    );
    var n = 0;
    for (final f in res) {
      if (f.path != null && await uploads.enqueue(f.path!, name: f.name)) n++;
    }
    messenger.showSnackBar(
      SnackBar(
        content: Text(
          n == 0
              ? 'No book selected'
              : 'Sending $n book${n == 1 ? '' : 's'} to your computer',
        ),
      ),
    );
  }

  Download? _downloadFor(Deps deps, String docId) {
    for (final d in deps.downloads.downloads) {
      if (d.docId == docId) return d;
    }
    return null;
  }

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
    for (final MapEntry(key: id, value: l) in listening.entries) {
      try {
        final f = await phoneProgress(l.download, l.position, parts: l.parts);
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
                  if (onPhone.contains(d.id)) d,
              ]
            : all,
        listening,
        offline: offline,
      );
      _docsMemo = (key: docsKey, docs: docs);
    }
    // Filtering and sorting a big library is redone only when an input
    // changed (a rebuild for the selection or a player tick reuses it).
    final key = Object.hashAll([docsKey, shelf, _query, _sort]);
    final memo = _memo;
    final List<DocSummary> inView, shown;
    if (memo != null && memo.key == key) {
      (inView, shown) = (memo.inView, memo.shown);
    } else {
      inView = filterShelf(docs, shelf, onPhone: onPhone);
      shown = sortDocs(filterDocs(inView, _query), _sort, phoneTimes: phone);
      _memo = (key: key, inView: inView, shown: shown);
    }
    _shown = shown;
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
      if (offline) const SliverToBoxAdapter(child: OfflineStrip()),
      SliverToBoxAdapter(
        child: _ShelfChips(
          docs: docs,
          collections: _collections,
          // Offline "All" already is "On this phone": no chip of its own.
          onPhone: offline ? const {} : onPhone,
          value: shelf,
          onChanged: (v) => setState(() => _shelf = v),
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
            onLongPress: _canSelect ? (d) => _startSelecting(d.id) : null,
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
        homeTab,
        ?deps.player,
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
        final docs = _docs;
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
              tooltip: 'Send a book',
              icon: const Icon(Icons.upload_file_rounded),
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
                  IconButton(
                    key: const Key('prepare-selected'),
                    tooltip: 'Prepare on computer',
                    icon: const Icon(Icons.record_voice_over_rounded),
                    onPressed: n == 0 ? null : () => _prepareSelected(deps),
                  ),
                  IconButton(
                    key: const Key('download-selected'),
                    tooltip: 'Download to this phone',
                    icon: const Icon(Icons.download_rounded),
                    onPressed: n == 0 ? null : () => _downloadSelected(deps),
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
            (docs == null || !docs.any((d) => _playsOffline(deps, d.id)));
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
            body: RefreshIndicator(
              onRefresh: _load,
              child: CustomScrollView(
                controller: _scroll,
                physics: const AlwaysScrollableScrollPhysics(),
                slivers: [
                  bar,
                  if (uploads.isNotEmpty)
                    SliverToBoxAdapter(child: _UploadsCard(deps.uploads)),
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
                  if (unreachable)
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
                            'here. You can also send a PDF or EPUB from this '
                            'phone.',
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
  });
  final List<DocSummary> docs;
  final List<PhoneCollection> collections;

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
        if (inShelf(d, k, onPhone: onPhone)) counts[k] = (counts[k] ?? 0) + 1;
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
        scrollDirection: Axis.horizontal,
        padding: const EdgeInsets.fromLTRB(16, 0, 8, 0),
        children: [
          chip(null, 'All'),
          if (onPhone.isNotEmpty) chip(shelfOnPhone, 'On this phone'),
          for (final (key, label) in smartShelves) chip(key, label),
          for (final c in collections) chip(collectionShelf(c.id), c.name),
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
  const _UploadsCard(this.uploads);
  final UploadManager uploads;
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
                      'Sending to your computer',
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
            for (final i in items)
              ListTile(
                dense: true,
                contentPadding: EdgeInsets.zero,
                title: Text(
                  i.name,
                  maxLines: 1,
                  overflow: TextOverflow.ellipsis,
                ),
                subtitle: switch (i.status) {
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
          ],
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
