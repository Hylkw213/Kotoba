import 'dart:async';

import 'package:flutter/material.dart';

import '../deps.dart';
import '../protocol/models.dart';
import '../state/app_state.dart';
import '../state/computer_library.dart';
import 'start_screen.dart';
import '../logic/library_view.dart';
import '../theme/tokens.dart';
import '../widgets/doc_card.dart';
import '../widgets/error_state.dart';
import '../widgets/prepare_sheet.dart';
import '../widgets/skeleton.dart';
import 'book_menu.dart';
import '../ui/ui.dart';
import '../state/home_tab.dart';
import 'book_list.dart';
import 'library_parts.dart';

/// The computer's books, shared by the Library and the computer's page.
class ComputerScope extends InheritedWidget {
  const ComputerScope({
    super.key,
    required this.computer,
    required super.child,
  });
  final ComputerLibrary computer;

  static ComputerLibrary? maybeOf(BuildContext context) =>
      context.dependOnInheritedWidgetOfExactType<ComputerScope>()?.computer;

  @override
  bool updateShouldNotify(ComputerScope old) => old.computer != computer;
}

/// Whether the computer is known not to have [docId] any more: it lists its
/// books now and this one isn't there, or its download found it gone.
bool goneFromComputer(Deps deps, ComputerLibrary? computer, String docId) {
  if (deps.downloads.books[docId]?.goneFromComputer ?? false) return true;
  final docs = computer?.docs;
  return docs != null && computer!.fresh && !docs.any((d) => d.id == docId);
}

/// Slides the computer's books down over the screen, to pick books to get
/// (they are followed in Downloads).
Future<void> openComputerBooks(BuildContext context) async {
  final computer = ComputerScope.maybeOf(context);
  // Only from the top: a second tap while it slides down opens no second
  // page (the first is above this one already).
  if (computer == null || ModalRoute.of(context)?.isCurrent == false) return;
  await showTopSheet<void>(
    context,
    builder: (_) => ComputerBooksScreen(computer: computer),
  );
}

/// The computer's library, to get books from: a page that slides down from
/// the computer's name in the Library's bar (#344).
class ComputerBooksScreen extends StatefulWidget {
  const ComputerBooksScreen({super.key, required this.computer});
  final ComputerLibrary computer;

  @override
  State<ComputerBooksScreen> createState() => _ComputerBooksScreenState();
}

class _ComputerBooksScreenState extends BookListState<ComputerBooksScreen> {
  @override
  ComputerLibrary get computer => widget.computer;

  @override
  String title(AppState app) => app.desktop?.name ?? 'Your computer';

  @override
  String get searchHint => "Search your computer's books";

  @override
  bool get addsToComputer => true;

  DesktopQueue? get _queue => computer.queue;

  /// Selection mode (the computer's books: hold one): taps toggle books
  /// instead of opening them, and the action bar offers Send to phone,
  /// Prepare and the rest.
  bool _selecting = false;

  final Set<String> _selected = {};

  Timer? _refresh;
  static const _refreshEvery = Duration(seconds: 10);

  @override
  void initState() {
    super.initState();
    // This page follows the computer while it shows: a book or its audio
    // deleted there goes from here too, and "Preparing 40%" moves on.
    unawaited(computer.refresh());
    _refresh = Timer.periodic(_refreshEvery, (_) => _lookAgain());
    computer.addListener(_dropGone);
  }

  @override
  void dispose() {
    _refresh?.cancel();
    computer.removeListener(_dropGone);
    super.dispose();
  }

  /// Not while the player or a sheet is over this page, or the app is out of
  /// sight (back in the app, the library is listed again anyway).
  void _lookAgain() {
    final seen = WidgetsBinding.instance.lifecycleState;
    if (seen == AppLifecycleState.paused || seen == AppLifecycleState.hidden) {
      return;
    }
    if (ModalRoute.of(context)?.isCurrent == false) return;
    unawaited(computer.refresh());
  }

  /// A selected book that is gone from the computer isn't selected any more.
  void _dropGone() {
    final docs = computer.docs;
    if (_selected.isEmpty || docs == null) return;
    final there = {for (final d in docs) d.id};
    if (_selected.every(there.contains)) return;
    setState(() => _selected.retainAll(there));
  }

  /// Back to the shell, on Downloads, where what was asked for is followed.
  void _toDownloads() {
    if (mounted) Navigator.of(context).maybePop();
    homeTab.value = kDownloadsTab;
  }

  /// A book played from the computer's books: it starts at once, and is in the
  /// Library from now on (#344).
  Future<void> _play(Deps deps, DocSummary d) async {
    if (!d.isReady || !deps.app.isConnected) return cannotPlay(deps, d);
    final dm = deps.downloads;
    unawaited(dm.library.add(d));
    unawaited(dm.texts.fetch(d));
    await resume(deps, d, autoplay: true);
  }

  /// Selection mode is for what the computer does with books.
  bool get _canSelect => Deps.of(context).app.isConnected;

  void _startSelecting([String? docId]) {
    setState(() {
      _selecting = true;
      if (docId != null) _selected.add(docId);
    });
  }

  void _exitSelecting() {
    setState(() {
      _selecting = false;
      _selected.clear();
    });
  }

  void _toggle(String docId) => setState(() {
    if (!_selected.remove(docId)) _selected.add(docId);
  });

  /// Selects every book in view, or clears the selection when they all are.
  void _toggleAll() => setState(() {
    final ids = shown.map((d) => d.id);
    if (shown.isNotEmpty && ids.every(_selected.contains)) {
      _selected.removeAll(ids);
    } else {
      _selected.addAll(ids);
    }
  });

  /// A book pressed and held: selected when the computer is in reach (what
  /// selected books are for happens there), else it says so. Never left to
  /// the tap, which would open the book (#334).
  void _holdToSelect(String docId) {
    if (_canSelect) return _startSelecting(docId);
    say('Selecting books needs your computer. Connect to it first.');
  }

  /// Whether something of [docId] is on its way to this phone (its card
  /// follows the progress).
  bool _isComing(Deps deps, String docId) {
    final dm = deps.downloads;
    final b = dm.books[docId];
    return dm.active.values.any((a) => a.docId == docId) ||
        (b != null && !b.isComplete) ||
        deps.tracker.exports.any(
          (e) => e.docId == docId && (e.isRunning || e.isFailed),
        );
  }

  /// Whether [docId] is in this phone's Library.
  bool _onPhone(Deps deps, String docId) =>
      deps.downloads.library.contains(docId);

  /// Whether the whole of [docId]'s audio is on this phone, or on its way.
  bool _audioComing(Deps deps, String docId) {
    if (downloadFor(deps, docId) != null) return true;
    final dm = deps.downloads;
    final b = dm.books[docId];
    return b != null && (b.isComplete || (b.prepare && !dm.isPaused(docId)));
  }

  List<DocSummary> _selectedReady() => [
    for (final d in computer.docs ?? const <DocSummary>[])
      if (_selected.contains(d.id) && d.isReady) d,
  ];

  /// "Send to phone" in selection mode.
  Future<void> _sendSelected(Deps deps) async {
    final ready = _selectedReady();
    if (ready.isEmpty) {
      say('None of these books is ready yet');
      return;
    }
    final everyBook =
        ready.length > 1 &&
        ready.length == computer.docs!.where((d) => d.isReady).length;
    _exitSelecting();
    await _send(deps, ready);
    if (everyBook) await _offerCollections(deps);
  }

  /// The whole library was sent to this phone: its collections can come too.
  /// Says nothing when they can't be read now or have nothing new; Manage
  /// collections has the same import.
  Future<void> _offerCollections(Deps deps) async {
    final own = deps.downloads.collections;
    final List<PhoneCollection> theirs;
    try {
      theirs = await computer.readCollections();
    } catch (_) {
      return;
    }
    final brings = own.preview(theirs);
    if (brings.created + brings.extended == 0) return;
    // Not over something else that was opened meanwhile.
    if (!mounted || ModalRoute.of(context)?.isCurrent != true) return;
    final ok = await showConfirmDialog(
      context,
      key: const Key('offer-collections'),
      title: 'Import the collections too?',
      message:
          'You sent every book on your computer. Its collections can come to '
          'this phone as well. Your own collections stay.',
      confirmLabel: 'Import',
      confirmKey: const Key('offer-collections-go'),
      cancelLabel: 'No',
    );
    if (!ok || !mounted) return;
    try {
      say(importedText(own.import(theirs)));
    } catch (_) {
      say(collectionsNotSavedText);
    }
  }

  /// Sends [docs] to this phone: their text and the audio made so far.
  Future<void> _send(Deps deps, List<DocSummary> docs) async {
    for (final d in docs) {
      await deps.downloads.sendToPhone(d);
    }
    if (!mounted) return;
    final n = docs.length;
    say(
      n == 1 ? 'Sent to this phone' : '$n books sent to this phone',
      actionLabel: 'Downloads',
      onAction: _toDownloads,
    );
  }

  /// "Prepare" in selection mode: the desktop's Prepare dialog (voice model
  /// and voice, with how long each model takes) for every selected book the
  /// computer has finished importing.
  Future<void> _prepareSelected(Deps deps) async {
    final ready = _selectedReady();
    if (ready.isEmpty) {
      say('None of these books is ready to prepare yet');
      return;
    }
    final choice = await showPrepareSheet(context, ready);
    if (choice == null || !mounted) return;
    _exitSelecting();
    await _afterPrepare(deps, ready, choice);
  }

  /// After the Prepare sheet: send the books to this phone as they are
  /// made, when it asked for that (books coming already are left alone),
  /// reload the library (the voices may have changed) and say what happens
  /// now.
  Future<void> _afterPrepare(
    Deps deps,
    List<DocSummary> docs,
    PrepareChoice choice,
  ) async {
    var sending = 0, here = 0;
    if (choice.download) {
      for (final d in docs) {
        if (_audioComing(deps, d.id)) {
          here++;
        } else {
          await deps.downloads.startBook(d);
          sending++;
        }
      }
    }
    if (!mounted) return;
    unawaited(load());
    String books(int n) => n == 1 ? '1 book' : '$n books';
    final n = choice.count;
    final parts = [
      sending > 0
          ? 'Preparing ${books(n)}; ${n == 1 ? 'it comes' : 'they come'} to '
                'this phone when ready'
          : 'Preparing ${books(n)} on your computer',
      if (here > 0) '$here on this phone already',
    ];
    say(
      parts.join(' · '),
      actionLabel: sending > 0 ? 'Downloads' : null,
      onAction: sending > 0 ? _toDownloads : null,
    );
  }

  /// The book menu (the "⋯" under a cover) among the computer's books: the
  /// desktop card's menu, and Send to phone.
  Future<void> _bookMenu(Deps deps, DocSummary d) async {
    final q = _queue?.itemFor(d.id);
    final a = await showBookMenu(
      context,
      d,
      connected: deps.app.isConnected,
      queued: q,
      prepared: isPrepared(d, queued: computer.queuedIds),
      onPhone: _onPhone(deps, d.id),
      audioOnPhone: _audioComing(deps, d.id),
    );
    if (a == null || !mounted) return;
    // The phone's own: the computer has no part in it.
    if (a == BookMenuAction.collections) {
      await addToCollection(deps, [d]);
      return;
    }
    final api = deps.app.api;
    if (api == null) return;
    Future<bool> attempt(Future<void> Function() fn) async {
      try {
        await fn();
        return true;
      } catch (e) {
        deps.app.noteTransportError(e);
        if (mounted) say(noComputerText);
        return false;
      }
    }

    switch (a) {
      case BookMenuAction.finish:
      case BookMenuAction.unfinish:
        final finish = a == BookMenuAction.finish;
        if (!await attempt(() => api.setFinished(d.id, finish))) return;
        if (!mounted) return;
        say(
          finish ? 'Marked as finished' : 'Marked as unfinished',
          actionLabel: 'Undo',
          onAction: () async {
            if (await attempt(() => api.setFinished(d.id, !finish))) {
              unawaited(load());
            }
          },
        );
      case BookMenuAction.prepare:
        final choice = await showPrepareSheet(context, [d]);
        if (choice == null || !mounted) return;
        await _afterPrepare(deps, [d], choice);
        return;
      case BookMenuAction.prepareNext:
        if (!await attempt(() => api.enqueue([d.id], position: 0))) return;
        if (mounted) say('Moved to the front of the queue');
      case BookMenuAction.dequeue:
      case BookMenuAction.unprepare:
        if (!await attempt(() => api.dequeue(d.id))) return;
        if (mounted) {
          say(
            a == BookMenuAction.dequeue
                ? 'Removed from the queue'
                : 'Removed from Prepared',
          );
        }
      case BookMenuAction.download:
        await _send(deps, [d]);
        return;
      case BookMenuAction.learn:
      case BookMenuAction.translation:
        return learnWith(deps, book: d);
      case BookMenuAction.unlearn:
        return unlearn(deps, d);
      case BookMenuAction.collections:
        return; // above
      case BookMenuAction.edit:
        final saved = await showEditDetailsSheet(context, api, d);
        if (saved == null || !mounted) return;
        say('Details saved');
      case BookMenuAction.reextract:
        if (!await confirmReextract(context)) return;
        if (!await attempt(() => api.reextract(d.id))) return;
        if (mounted) say('Extracting the text again on your computer');
      case BookMenuAction.delete:
        if (!await confirmDeleteBook(context, d)) return;
        if (!await attempt(() => api.deleteDoc(d.id))) return;
        if (!mounted) return;
        computer.dropDocs({d.id});
        say('Moved to the Trash on your computer');
    }
    if (mounted) unawaited(load());
  }

  /// Selection mode's More: Mark as finished or unfinished, Remove from
  /// queue, Re-extract text and Delete for every selected book.
  Future<void> _moreSelected(Deps deps) async {
    final api = deps.app.api;
    if (api == null) return;
    final docs = [
      for (final d in shown)
        if (_selected.contains(d.id)) d,
    ];
    if (docs.isEmpty) return;
    final queued = computer.queuedIds;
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
          case SelectionMoreAction.finish:
          case SelectionMoreAction.unfinish:
            if (!d.isReady) continue;
            await api.setFinished(d.id, a == SelectionMoreAction.finish);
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
      if (mounted) say(noComputerText);
      unawaited(load());
      return;
    }
    if (!mounted) return;
    if (a == SelectionMoreAction.delete) {
      computer.dropDocs({for (final d in docs) d.id});
    }
    _exitSelecting();
    say(switch (a) {
      SelectionMoreAction.finish => '${books(done)} marked as finished',
      SelectionMoreAction.unfinish => '${books(done)} marked as unfinished',
      SelectionMoreAction.dequeue => '${books(done)} removed from the queue',
      SelectionMoreAction.reextract =>
        'Extracting the text of ${books(done)} again on your computer',
      SelectionMoreAction.delete =>
        '${books(done)} moved to the Trash on your computer',
    });
    unawaited(load());
  }

  /// "Add to collection…" in selection mode.
  Future<void> _collectSelected(Deps deps) async {
    final docs = [
      for (final d in shown)
        if (_selected.contains(d.id)) d,
    ];
    if (docs.isEmpty) return;
    final to = await addToCollection(deps, docs);
    if (!mounted || to == null) return;
    _exitSelecting();
    final n = docs.length;
    say('${n == 1 ? '1 book' : '$n books'} added to $to');
  }

  /// Few of the computer's books are on their way: only those follow it.
  @override
  bool followsProgress(Deps deps, String docId) => _isComing(deps, docId);

  @override
  /// A book on the computer: marked when it is on this phone too.
  Widget card(Deps deps, DocSummary d, {required bool showSeries}) => DocCard(
    doc: d,
    showSeries: showSeries,
    onPhone: _onPhone(deps, d.id),
    status:
        coming(deps, d.id) ??
        queueStatus(
          _queue?.itemFor(d.id),
          paused:
              (_queue?.paused ?? false) || (_queue?.downloadsPaused ?? false),
        ),
    onMore: _selecting ? null : () => _bookMenu(deps, d),
    selected: _selecting ? _selected.contains(d.id) : null,
    onTap: _selecting ? () => _toggle(d.id) : () => _play(deps, d),
    onLongPress: _selecting ? () => _toggle(d.id) : () => _holdToSelect(d.id),
  );

  List<Widget> _sections(Deps deps, List<DocSummary> all) {
    final (:docs, :times, :key) = listened(deps, all);
    final shelf = activeShelf(deps);
    final offline = !deps.app.isConnected;
    final onPhone = {
      for (final d in all)
        if (_onPhone(deps, d.id)) d.id,
    };
    final inView = showBooks(
      docs,
      key: key,
      shelf: shelf,
      times: times,
      onPhone: onPhone,
    );
    final searched = query.trim();
    if (searched.isNotEmpty && shown.isEmpty) {
      return [
        note('No books match "$searched".', key: const Key('no-matches')),
      ];
    }
    return [
      SliverToBoxAdapter(
        child: ShelfChips(
          docs: docs,
          collections: collections,
          onPhone: onPhone,
          queued: computer.queuedIds,
          value: shelf,
          onChanged: (v) => setState(() => this.shelf = v),
          onManage: () => unawaited(manageCollections(deps)),
        ),
      ),
      if (shelf == shelfLearning && !offline) addLearningBook(deps),
      if (shelf != null && inView.isEmpty)
        note('No books on this shelf.', key: const Key('empty-shelf')),
      ...bookGrid(),
    ];
  }

  /// Placeholder grid shaped like the library while it loads.
  Widget _skeleton() => SliverMainAxisGroup(
    slivers: [
      const SliverToBoxAdapter(child: SectionHeader('All books')),
      grid(
        context,
        9,
        (_, w) => Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            SkeletonCover(width: w),
            const SizedBox(height: Space.s4),
            SkeletonLine(width: w * 0.85, height: 14),
            const SizedBox(height: Space.s3),
            SkeletonLine(width: w * 0.5),
          ],
        ),
      ),
    ],
  );

  /// What the page shows when it can't list the computer's books (null when
  /// it can).
  Widget? _computerProblem(Deps deps, List<DocSummary>? docs) {
    final app = deps.app;
    if (!app.isPaired) {
      return ErrorState(
        key: const Key('computer-unpaired'),
        icon: Icons.computer_outlined,
        title: 'No computer paired',
        message:
            'Pair with Kotoba on your computer to get books from it, with '
            'the audio it makes.',
        actionLabel: 'Pair with your computer',
        onAction: () => openPairScreen(context),
      );
    }
    if (!app.isConnected && app.status != ConnStatus.connecting) {
      return ErrorState(
        key: const Key('library-unreachable'),
        icon: Icons.wifi_off_rounded,
        title: "Can't reach Kotoba on your computer",
        message: 'Make sure Kotoba is open and on the same Wi-Fi.',
        onRetry: load,
        secondaryLabel: 'See the books on this phone',
        onSecondary: () => Navigator.of(context).maybePop(),
      );
    }
    final error = computer.error;
    if (docs == null && error != null) {
      return Semantics(
        liveRegion: true,
        child: ErrorState(
          key: const Key('library-error'),
          title: "Couldn't load the library",
          message: error,
          onRetry: load,
        ),
      );
    }
    if (docs != null && docs.isEmpty) {
      return ErrorState(
        key: const Key('computer-empty'),
        icon: Icons.menu_book_outlined,
        title: 'No books on your computer yet',
        message:
            'Books you add to Kotoba on your computer show up here. You can '
            'also send it a book or document from this phone.',
        actionLabel: 'Send a book',
        onAction: pick,
      );
    }
    return null;
  }

  @override
  Widget get leading => IconButton(
    key: const Key('computer-close'),
    tooltip: 'Close',
    icon: const Icon(Icons.expand_less_rounded),
    onPressed: () => Navigator.of(context).maybePop(),
  );

  @override
  List<Widget> actions(Deps deps) => [
    if (_canSelect && (computer.docs?.isNotEmpty ?? false))
      IconButton(
        key: const Key('select-button'),
        tooltip: 'Select books',
        icon: const Icon(Icons.checklist_rounded),
        onPressed: _startSelecting,
      ),
    if (deps.app.isPaired)
      IconButton(
        key: const Key('send-book'),
        tooltip: 'Send a book to your computer',
        icon: const Icon(Icons.upload_file_rounded),
        onPressed: pick,
      ),
  ];

  @override
  Widget? modeBar() {
    if (!_selecting) return null;
    final n = _selected.length;
    final allSelected =
        shown.isNotEmpty && shown.every((d) => _selected.contains(d.id));
    return SliverAppBar(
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
            allSelected ? Icons.deselect_rounded : Icons.select_all_rounded,
          ),
          onPressed: _toggleAll,
        ),
      ],
    );
  }

  @override
  Widget modeActions(Deps deps) => _SelectionActions(
    enabled: _selected.isNotEmpty,
    onSend: () => _sendSelected(deps),
    onPrepare: () => _prepareSelected(deps),
    onMore: () => _moreSelected(deps),
    onCollection: () => _collectSelected(deps),
  );

  @override
  void leaveMode() => _exitSelecting();

  @override
  List<Widget> slivers(Deps deps) {
    // Lost the computer while selecting: nothing to do with them now.
    if (_selecting && !deps.app.isConnected) {
      WidgetsBinding.instance.addPostFrameCallback((_) {
        if (mounted && _selecting) _exitSelecting();
      });
    }
    final docs = computer.docs;
    if (_computerProblem(deps, docs) case final problem?) {
      return [SliverFillRemaining(hasScrollBody: false, child: problem)];
    }
    if (docs == null) return [_skeleton()];
    final cs = Theme.of(context).colorScheme;
    return [
      if (computer.error != null)
        SliverToBoxAdapter(
          child: ListTile(
            leading: Icon(Icons.error_outline_rounded, color: cs.error),
            title: Text(computer.error!),
            trailing: TextButton(
              onPressed: load,
              child: const Text('Try again'),
            ),
          ),
        ),
      ..._sections(deps, docs),
    ];
  }
}

/// Selection mode's action bar, in the navigation bar's place: every bulk
/// action as an icon over a word (the desktop's selection bar names them
/// too), so nothing hides in an overflow menu.
class _SelectionActions extends StatelessWidget {
  const _SelectionActions({
    required this.enabled,
    required this.onSend,
    required this.onPrepare,
    required this.onMore,
    required this.onCollection,
  });
  final bool enabled;
  final VoidCallback onSend;
  final VoidCallback onPrepare;
  final VoidCallback onMore;
  final VoidCallback onCollection;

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
              padding: const EdgeInsets.symmetric(vertical: Space.s5),
              child: Column(
                mainAxisSize: MainAxisSize.min,
                children: [
                  Icon(icon, size: 24),
                  const SizedBox(height: Space.s2),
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
              padding: const EdgeInsets.symmetric(
                horizontal: Space.s2,
                vertical: Space.s1,
              ),
              child: Row(
                children: [
                  action(
                    'send-selected',
                    Icons.send_to_mobile_outlined,
                    'Send',
                    'Send to phone, with the audio made so far',
                    onSend,
                  ),
                  action(
                    'prepare-selected',
                    Icons.record_voice_over_outlined,
                    'Prepare',
                    'Prepare, and send to this phone when ready',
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
