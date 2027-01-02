import 'dart:async';

import 'package:flutter/material.dart';

import '../app_message.dart';
import '../deps.dart';
import '../state/phone_voices.dart';
import '../protocol/models.dart';
import '../state/app_state.dart';
import '../state/computer_library.dart';
import '../state/download_manager.dart' show ActiveStatus;
import '../state/chunk_downloader.dart' show BookDownloader, BookDownloadStatus;
import '../state/local_books.dart';
import '../state/add_books.dart';
import '../logic/download_text.dart' show wholePercent;
import '../logic/history.dart';
import '../logic/library_view.dart';
import '../player/left_off_text.dart' show phoneProgress;
import '../player/logic/sync_decision.dart' show parseDesktopTime;
import '../player/player_entry.dart';
import '../player/player_host.dart' show PlayerHost;
import '../player/player_store.dart' show SavedPosition;
import '../theme/tokens.dart';
import '../storage/download.dart';
import '../widgets/doc_card.dart';
import 'book_menu.dart';
import 'learning_pair_screen.dart';
import '../ui/ui.dart';
import '../state/home_tab.dart';

/// A book's newest listening position on this phone, and what to read its
/// timeline from.
typedef _PhoneListening = ({
  Download download,
  SavedPosition position,
  BookDownloader? parts,
});

/// Shown when the computer doesn't answer.
const noComputerText =
    "Couldn't reach your computer. Check that Kotoba is open.";

/// A page with a grid of books: the Library (the books on this phone) and
/// the computer's books (#344). What both do lives here: the bar with search
/// and sort, the shelf that is chosen, the grid, and what a book needs to be
/// opened, learnt with or shown as listened to.
abstract class BookListState<T extends StatefulWidget> extends State<T> {
  /// The computer's books, shared by both pages.
  ComputerLibrary get computer;

  // ---- what the two pages do differently ----------------------------------

  String title(AppState app);
  String get searchHint;

  /// Before the title: the way back, on a page that has one.
  Widget? get leading => null;

  /// The bar's actions before Search and Sort (not while searching).
  List<Widget> actions(Deps deps);

  /// Everything under the bar. Sets [shown] to the books in the grid.
  List<Widget> slivers(Deps deps);

  Widget card(Deps deps, DocSummary d, {required bool showSeries});

  /// Whether [docId]'s card shows how far its download is.
  bool followsProgress(Deps deps, String docId);

  /// Whether this page has the smart shelf [shelf].
  bool hasShelf(String shelf) => true;

  /// Whether books added here go to the computer only.
  bool get addsToComputer;

  /// [learnWith] added a book.
  void onLearningAdded() {}

  /// A mode that takes over the bar (selecting books): its bar, the actions
  /// at the bottom, and how Back leaves it.
  Widget? modeBar() => null;
  Widget? modeActions(Deps deps) => null;
  void leaveMode() {}

  // ---- search, sort and shelf ---------------------------------------------

  bool searching = false;
  String query = '';
  LibrarySort sort = LibrarySort.recent;
  String? shelf;

  /// The phone's own collections, the same on both pages.
  List<PhoneCollection> get collections =>
      Deps.of(context).downloads.collections.all;

  /// The last filtered and sorted lists, and what they were made from.
  ({int key, List<DocSummary> inView, List<DocSummary> shown})? _memo;

  /// The books the page works with (see [listened]) and their inputs.
  ({int key, List<DocSummary> docs})? _docsMemo;

  /// The books the grid shows right now, for Select all.
  List<DocSummary> shown = const [];

  final scroll = ScrollController();

  final _searchCtl = TextEditingController();

  @override
  void dispose() {
    scroll.dispose();
    _searchCtl.dispose();
    super.dispose();
  }

  void _toggleSearch() => setState(() {
    searching = !searching;
    if (!searching) {
      query = '';
      _searchCtl.clear();
    }
  });

  Future<void> load() => computer.load();

  // ---- opening a book ------------------------------------------------------

  /// Tapping a book opens it in the player where you left off ([autoplay]:
  /// and plays it): the downloaded file when there is one, else what is
  /// saved plus streaming, else a stream while connected, else the phone
  /// voice. A book that cannot play says why.
  Future<void> resume(Deps deps, DocSummary d, {bool autoplay = false}) async {
    final dl = downloadFor(deps, d.id);
    if (deps.player != null) {
      if (dl != null) return openPlayer(context, dl, autoplay: autoplay);
      if (deps.app.isConnected && d.isReady) {
        try {
          return await openStreamPlayer(context, d, autoplay: autoplay);
        } catch (e) {
          deps.app.noteTransportError(e);
          if (!mounted) return;
          ScaffoldMessenger.of(
            context,
          ).showSnackBar(messageSnackBar('Could not start streaming'));
          return;
        }
      }
    }
    if (deps.player != null && dl == null) {
      // Out of the computer's reach: some chapters are better than nothing.
      final some = deps.downloads.chaptersFile(d.id);
      final parts = deps.downloads.books[d.id];
      if (some != null && !(parts?.hasPlayable ?? false)) {
        return openPlayer(context, some, autoplay: autoplay);
      }
    }
    final saved = deps.downloads.books[d.id];
    final hasAudio = saved != null && saved.hasPlayable;
    // Read in again on the computer just now (or when it was last in reach):
    // what is on this phone still plays.
    if (deps.player != null &&
        dl == null &&
        (d.isReady ||
            hasAudio ||
            !deps.app.isConnected && _phoneCanRead(deps, d.id))) {
      final phone = !hasAudio && _phoneCanRead(deps, d.id);
      if (phone && !await hasPhoneVoice(deps, d)) return;
      if (!mounted) return;
      if (!hasAudio && !phone) {
        // Nothing of it on this phone and the computer is out of reach: say
        // so rather than opening a player that can only spin.
        ScaffoldMessenger.of(context)
          ..hideCurrentSnackBar()
          ..showSnackBar(
            messageSnackBar(
              deps.downloads.texts.has(d.id)
                  ? 'The phone voice is off — turn it on in Settings to '
                        'listen without your computer'
                  : 'Its text isn’t on this phone yet — connect to your '
                        'computer to listen',
            ),
          );
        return;
      }
      try {
        return await openStreamPlayer(context, d, autoplay: autoplay);
      } catch (e) {
        deps.app.noteTransportError(e);
        return;
      }
    }
    cannotPlay(deps, d);
  }

  /// Whether the phone has a voice for [d]; says so when it hasn't.
  Future<bool> hasPhoneVoice(Deps deps, DocSummary d) async {
    final voices = deps.player!.phoneVoices!;
    final language = d.language ?? deps.downloads.texts.doc(d.id)?.language;
    await voices.loadFor(language);
    final problem = voices.problemFor(language);
    if (problem == null || !mounted) return problem == null;
    ScaffoldMessenger.of(context)
      ..hideCurrentSnackBar()
      ..showSnackBar(
        messageSnackBar(
          problem.message(language),
          key: const Key('no-phone-voice'),
          actionLabel: 'Voices',
          onAction: () => unawaited(voices.openSettings()),
        ),
      );
    return false;
  }

  /// Whether the phone voice can read [docId] without the computer (its text
  /// is here and the phone voice is on).
  bool _phoneCanRead(Deps deps, String docId) {
    final voices = deps.player?.phoneVoices;
    return voices != null &&
        voices.mode != PhoneVoiceMode.off &&
        deps.downloads.texts.has(docId);
  }

  void cannotPlay(Deps deps, DocSummary d) {
    final failed = d.status == 'error' || d.status == 'failed';
    ScaffoldMessenger.of(context)
      ..hideCurrentSnackBar()
      ..showSnackBar(
        messageSnackBar(
          failed
              ? 'This book could not be prepared on your computer'
              : !d.isReady
              ? 'Still being prepared on your computer'
              : !deps.app.isConnected
              ? 'Not on this phone — connect to your computer to listen'
              : 'Could not start this book',
          key: const Key('cannot-play'),
        ),
      );
  }

  /// The file of the whole book; one with some chapters doesn't count.
  Download? downloadFor(Deps deps, String docId) =>
      deps.downloads.bookFile(docId);

  /// What is coming to this phone for the computer's book [docId], for its
  /// card ("Downloading 40%"); null when nothing is.
  String? coming(Deps deps, String docId) {
    final dm = deps.downloads;
    final offline = !deps.app.isConnected;
    final files = dm.active.values.where((a) => a.docId == docId);
    for (final a in files) {
      if (a.status == ActiveStatus.failed) continue;
      if (offline) return 'Waiting for your computer';
      final f = a.fraction;
      return f == null ? 'Downloading…' : 'Downloading ${wholePercent(f)}%';
    }
    if (files.isNotEmpty) return 'Download stopped';
    final b = dm.books[docId];
    if (b != null && !b.isComplete && !dm.sentAll(docId)) {
      final p = b.shown;
      return switch (b.status) {
        BookDownloadStatus.paused =>
          b.goneFromComputer ? 'No longer on your computer' : 'Download paused',
        BookDownloadStatus.queued => 'Waiting to download',
        BookDownloadStatus.offline => 'Waiting for your computer',
        BookDownloadStatus.storageFull => 'This phone is full',
        BookDownloadStatus.waiting => 'Being prepared on your computer',
        _ =>
          p.total == 0
              ? 'Downloading…'
              : 'Downloading ${wholePercent(p.fraction)}%',
      };
    }
    for (final e in deps.tracker.exports) {
      if (e.docId != docId) continue;
      if (e.isRunning) {
        if (offline) return 'Waiting for your computer';
        final f = exportFraction(
          stage: e.stage,
          message: e.message,
          fraction: e.fraction,
        );
        return 'Making a file on computer ${percentLabel(f)}';
      }
      if (e.isFailed) return "Couldn't make the file";
    }
    return null;
  }

  void say(String text, {String? actionLabel, VoidCallback? onAction}) =>
      showMessage(context, text, actionLabel: actionLabel, onAction: onAction);

  // ---- collections ---------------------------------------------------------

  /// "Add to collection…" for [docs]; the collection several books went to.
  Future<String?> addToCollection(Deps deps, List<DocSummary> docs) =>
      showAddToCollectionSheet(context, deps.downloads.collections, docs: docs);

  Future<void> manageCollections(Deps deps) => showManageCollectionsSheet(
    context,
    deps.downloads.collections,
    readComputer: deps.app.isPaired ? computer.readCollections : null,
  );

  // ---- learning and adding -------------------------------------------------

  /// Adds a book to learn a language with, or shows [book]'s translation.
  /// [file] is a book only the phone has.
  Future<void> learnWith(Deps deps, {DocSummary? book, BookFile? file}) async {
    final library = deps.downloads.library;
    Set<String> learned() => {
      for (final d in library.docs)
        if (d.learning) d.id,
    };
    final before = learned();
    final open = await showLearningPair(context, book: book, file: file);
    if (!mounted) return;
    await load();
    if (!mounted) return;
    if (learned().difference(before).isNotEmpty) onLearningAdded();
    if (open == null) return;
    // As it is now: learning is on for it.
    final now = computer.docs?.where((d) => d.id == open.id).firstOrNull;
    final doc = now ?? open;
    unawaited(library.add(doc));
    unawaited(deps.downloads.texts.fetch(doc));
    await resume(deps, doc);
  }

  /// Takes [d] out of Learning; false when the computer couldn't be told.
  Future<void> unlearn(Deps deps, DocSummary d) async {
    Future<bool> set(bool on) async {
      try {
        await deps.app.api!.setLearning(d.id, on);
      } catch (e) {
        deps.app.noteTransportError(e);
        if (mounted) say(noComputerText);
        return false;
      }
      deps.player?.refreshLearning();
      if (mounted) unawaited(load());
      return true;
    }

    if (!await set(false) || !mounted) return;
    say(
      'Removed from Languages',
      actionLabel: 'Undo',
      onAction: () => unawaited(set(true)),
    );
  }

  Future<void> pick() async {
    final deps = Deps.of(context);
    if (deps.app.isPaired) {
      final what = await showAddBookMenu(
        context,
        connected: deps.app.isConnected,
        toComputer: addsToComputer,
      );
      if (what == null || !mounted) return;
      if (what == AddBookAction.learn) return learnWith(deps);
    }
    final said = await pickBooks(
      deps.uploads,
      deps.downloads.local,
      toComputer: addsToComputer,
    );
    if (said != null) showAppMessage(said);
  }

  // ---- listened to on this phone -------------------------------------------

  /// The phone's newest saved listening position per doc: downloaded files
  /// (by export) and books saved part by part (`stream-<doc>`).
  Map<String, _PhoneListening> _phoneListening(
    Deps deps,
    List<DocSummary> all,
  ) {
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
    final books = deps.downloads.books;
    // Streamed or read with the phone voice: a place under the book's own
    // id, with its saved parts when there are any.
    for (final d in all) {
      take(
        LocalBooks.owns(d.id)
            ? streamDownloadFor(d)
            : Download(
                exportId: PlayerHost.streamId(d.id),
                docId: d.id,
                docTitle: '',
                format: 'stream',
                filename: '',
                path: '',
                sizeBytes: 0,
                downloadedAt: DateTime.fromMillisecondsSinceEpoch(0),
              ),
        books[d.id],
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
          final l when _phoneIsNewer(d, l.position, offline) =>
            d.withPhoneListening(progress: _phoneProgress[d.id]),
          _ => d,
        },
    ];
  }

  static bool _phoneIsNewer(DocSummary d, SavedPosition phone, bool offline) {
    if (!hasDesktopHistory(d)) return true;
    // The same place, maybe saved here once more after it was sent: the
    // desktop knows how far that is, and whether the book counts as finished.
    if (d.readingProgress != null &&
        phone.sentenceId != null &&
        phone.sentenceId == d.positionSentenceId &&
        (phone.offsetS - d.positionOffsetS).abs() < 0.001) {
      return false;
    }
    final desk = parseDesktopTime(d.lastActiveAt);
    return desk == null ? offline : phone.updatedAt.isAfter(desk);
  }

  /// [all] with the phone's own listening folded in, when each was last
  /// listened to here, and a key that changes with any of it.
  ({List<DocSummary> docs, Map<String, DateTime> times, int key}) listened(
    Deps deps,
    List<DocSummary> all,
  ) {
    final listening = _phoneListening(deps, all);
    final times = {
      for (final MapEntry(:key, :value) in listening.entries)
        key: value.position.updatedAt,
    };
    final offline = !deps.app.isConnected;
    final phoneKey = Object.hashAllUnordered([
      for (final e in times.entries) Object.hash(e.key, e.value),
    ]);
    // The phone's percentages load in the background (timelines from disk);
    // the screen rebuilds with them.
    if (_phoneProgressKey != phoneKey) {
      _phoneProgressKey = phoneKey;
      if (listening.isEmpty) {
        _phoneProgress = const {};
      } else {
        // Never during this build: a load can finish without waiting.
        Future.microtask(() => _loadPhoneProgress(listening, phoneKey));
      }
    }
    // Listening on this phone counts as started.
    final key = Object.hash(
      identityHashCode(all),
      offline,
      phoneKey,
      identityHashCode(_phoneProgress),
    );
    var memo = _docsMemo;
    if (memo == null || memo.key != key) {
      memo = _docsMemo = (
        key: key,
        docs: _withPhoneListening(all, listening, offline: offline),
      );
    }
    return (docs: memo.docs, times: times, key: key);
  }

  // ---- the books in view ---------------------------------------------------

  /// The selected shelf, or null when it is gone (a collection that was
  /// removed, "On this phone" in the Library, where every book is).
  String? activeShelf(Deps deps) {
    final s = shelf;
    if (s != null && !hasShelf(s)) return null;
    if (s != null &&
        s.startsWith('c:') &&
        !collections.any((c) => collectionShelf(c.id) == s)) {
      return null;
    }
    return s;
  }

  /// Puts [docs] on [shelf], searches and sorts them into [shown]; returns
  /// the shelf's books before the search. Filtering and sorting a big library
  /// is redone only when an input changed (a rebuild for the selection or a
  /// player tick reuses it); [key] stands for [docs].
  List<DocSummary> showBooks(
    List<DocSummary> docs, {
    required int key,
    required String? shelf,
    required Map<String, DateTime> times,
    Set<String> onPhone = const {},
  }) {
    final queued = computer.queuedIds;
    final all = Object.hashAll([
      key,
      shelf,
      query,
      sort,
      Object.hashAllUnordered(queued),
      Object.hashAllUnordered(onPhone),
      identityHashCode(collections),
    ]);
    var memo = _memo;
    if (memo == null || memo.key != all) {
      final inView = filterShelf(
        docs,
        shelf,
        onPhone: onPhone,
        queued: queued,
        collections: collections,
      );
      memo = _memo = (
        key: all,
        inView: inView,
        shown: sortDocs(filterDocs(inView, query), sort, phoneTimes: times),
      );
    }
    shown = memo.shown;
    return memo.inView;
  }

  bool get grouped => sort == LibrarySort.author || sort == LibrarySort.series;

  static int _columns(double width) =>
      width < 600 ? 3 : (width / 160).floor().clamp(4, 8);

  /// A grid of [count] cells, each built only when it scrolls into view.
  Widget grid(
    BuildContext context,
    int count,
    Widget Function(int i, double w) cell,
  ) {
    return SliverPadding(
      padding: const EdgeInsets.fromLTRB(
        Space.s7,
        Space.s2,
        Space.s7,
        Space.s7,
      ),
      sliver: SliverLayoutBuilder(
        builder: (context, c) {
          final cols = _columns(c.crossAxisExtent + 32);
          const gap = 12.0;
          final w = (c.crossAxisExtent - gap * (cols - 1)) / cols;
          return SliverGrid(
            gridDelegate: SliverGridDelegateWithFixedCrossAxisCount(
              crossAxisCount: cols,
              mainAxisSpacing: Space.s7,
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

  Widget _tile(DocSummary d, {bool showSeries = false}) {
    final deps = Deps.of(context);
    if (!followsProgress(deps, d.id)) {
      return card(deps, d, showSeries: showSeries);
    }
    return ListenableBuilder(
      listenable: Listenable.merge([deps.downloads, deps.tracker]),
      builder: (_, _) => card(deps, d, showSeries: showSeries),
    );
  }

  /// The grid of the books [shown], under author or series headings when it
  /// is sorted by those; [first] cards of [firstCard] lead it.
  List<Widget> bookGrid({int first = 0, Widget Function(int i)? firstCard}) => [
    if (grouped) ...[
      if (first > 0) grid(context, first, (i, _) => firstCard!(i)),
      for (final g in groupDocs(shown, sort)) ...[
        SliverToBoxAdapter(
          child: SectionHeader(g.heading, count: g.docs.length),
        ),
        grid(
          context,
          g.docs.length,
          (i, _) => _tile(g.docs[i], showSeries: true),
        ),
      ],
    ] else
      _wholeGrid(shown, first, firstCard),
  ];

  /// The books are the ones of this build, also for a card built later.
  Widget _wholeGrid(
    List<DocSummary> docs,
    int first,
    Widget Function(int i)? firstCard,
  ) => grid(
    context,
    first + docs.length,
    (i, _) => i < first ? firstCard!(i) : _tile(docs[i - first]),
  );

  /// A line in the grid's place: no matches, an empty shelf.
  Widget note(String text, {required Key key}) => SliverToBoxAdapter(
    child: Padding(
      padding: const EdgeInsets.all(48),
      child: Center(
        child: Text(text, key: key, textAlign: TextAlign.center),
      ),
    ),
  );

  /// Above the Languages shelf while the computer is in reach.
  Widget addLearningBook(Deps deps) => SliverToBoxAdapter(
    child: Padding(
      padding: const EdgeInsets.fromLTRB(
        Space.s7,
        Space.s6,
        Space.s7,
        Space.s4,
      ),
      child: Align(
        alignment: Alignment.centerLeft,
        child: OutlinedButton.icon(
          key: const Key('shelf-add-learning'),
          onPressed: () => learnWith(deps),
          icon: const Icon(Icons.add_rounded),
          label: const Text('Add a language book'),
        ),
      ),
    ),
  );

  @override
  Widget build(BuildContext context) {
    final deps = Deps.of(context);
    return ListenableBuilder(
      // Not the download manager itself: it ticks with every saved part,
      // and this (hidden, in an IndexedStack) tab would rebuild each time.
      // The tab coming into view, and the player opening, pausing or
      // closing, pick up where the phone has listened since (positions are saved every
      // few seconds, too often to rebuild on).
      listenable: Listenable.merge([
        deps.app,
        computer,
        deps.uploads,
        deps.downloads.phoneBooks,
        deps.downloads.library,
        deps.downloads.collections,
        deps.downloads.local,
        deps.downloads.local.importing,
        deps.downloads.texts,
        homeTab,
        ?deps.player,
        ?deps.player?.phoneVoices,
      ]),
      builder: (context, _) {
        final size = MediaQuery.sizeOf(context);
        final buttons = <Widget>[
          if (!searching) ...actions(deps),
          IconButton(
            key: const Key('search-button'),
            tooltip: searching ? 'Close search' : 'Search',
            icon: Icon(searching ? Icons.close_rounded : Icons.search_rounded),
            onPressed: _toggleSearch,
          ),
          PopupMenuButton<LibrarySort>(
            key: const Key('sort-button'),
            tooltip: 'Sort',
            icon: const Icon(Icons.sort_rounded),
            initialValue: sort,
            onSelected: (v) => setState(() => sort = v),
            itemBuilder: (_) => [
              for (final v in LibrarySort.values)
                CheckedPopupMenuItem(
                  key: Key('sort-${v.name}'),
                  value: v,
                  checked: v == sort,
                  child: Text(v.label),
                ),
            ],
          ),
        ];
        // Built before the bar: a selection bar reads [shown].
        shown = const [];
        final body = slivers(deps);
        final mode = modeBar();
        final name = Text(title(deps.app));
        final Widget bar =
            mode ??
            (searching
                ? SliverAppBar(
                    pinned: true,
                    title: TextField(
                      key: const Key('search-field'),
                      controller: _searchCtl,
                      autofocus: true,
                      textInputAction: TextInputAction.search,
                      decoration: InputDecoration(
                        hintText: searchHint,
                        border: InputBorder.none,
                      ),
                      onChanged: (v) => setState(() => query = v),
                    ),
                    actions: buttons,
                  )
                // The large title takes 152dp: on a short (landscape) screen
                // a small bar leaves the room to the books.
                : size.height < 480
                ? SliverAppBar(
                    pinned: true,
                    leading: leading,
                    title: name,
                    actions: buttons,
                  )
                : SliverAppBar.large(
                    pinned: true,
                    leading: leading,
                    title: name,
                    actions: buttons,
                  ));
        return PopScope(
          // Back leaves selection mode, then closes search, then the page.
          canPop: mode == null && !searching,
          onPopInvokedWithResult: (didPop, _) {
            if (didPop) return;
            if (mode != null) {
              leaveMode();
            } else if (searching) {
              _toggleSearch();
            }
          },
          child: Scaffold(
            bottomNavigationBar: mode == null ? null : modeActions(deps),
            body: RefreshIndicator(
              onRefresh: load,
              child: CustomScrollView(
                controller: scroll,
                physics: const AlwaysScrollableScrollPhysics(),
                slivers: [bar, ...body],
              ),
            ),
          ),
        );
      },
    );
  }
}
