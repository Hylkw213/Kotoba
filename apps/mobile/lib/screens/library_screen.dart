import 'dart:async';

import 'package:flutter/material.dart';

import '../deps.dart';
import '../epub/zip_file.dart' show EpubProblem;
import '../protocol/models.dart';
import '../state/app_state.dart';
import '../state/computer_library.dart';
import '../state/download_manager.dart' show ActiveStatus;
import '../state/local_books.dart';
import '../state/add_books.dart';
import 'start_screen.dart';
import '../state/upload_manager.dart';
import '../storage/stores.dart';
import '../logic/history.dart';
import '../logic/library_view.dart';
import '../logic/search_fold.dart';
import '../player/player_entry.dart';
import '../player/player_host.dart' show PlayerHost;
import '../theme/tokens.dart';
import '../widgets/connection_banner.dart';
import '../widgets/doc_card.dart';
import '../widgets/error_state.dart';
import 'book_menu.dart';
import '../ui/ui.dart';
import '../widgets/confirm_stop.dart';
import '../state/home_tab.dart';
import 'book_list.dart';
import 'computer_books_screen.dart';
import 'library_parts.dart';

/// The Library: the books on this phone, the same with the computer in reach
/// or not (#344). Added here, or sent from the computer.
class LibraryScreen extends StatefulWidget {
  const LibraryScreen({super.key, required this.computer});

  /// The computer's books, for what the Library says and asks about them.
  final ComputerLibrary computer;

  @override
  State<LibraryScreen> createState() => _LibraryScreenState();
}

class _LibraryScreenState extends BookListState<LibraryScreen> {
  @override
  ComputerLibrary get computer => widget.computer;

  @override
  String title(AppState app) => 'Library';

  @override
  String get searchHint => 'Search your books';

  @override
  bool get addsToComputer => false;

  /// Every book here is on this phone, and Prepared (made on the computer)
  /// is Full audio here.
  @override
  bool hasShelf(String shelf) =>
      shelf != shelfOnPhone && shelf != shelfPrepared;

  /// A new one has no audio yet: it must not land out of sight.
  @override
  void onLearningAdded() => setState(() => _audio = AudioFilter.all);

  /// The Library's audio filter as chosen here. Until then: Full audio
  /// when the phone has such books, else All books (#344). Not fixed at
  /// the first frame: what is saved on the phone is still being looked at.
  AudioFilter? _audio;

  /// What the filter was before the Learning shelf set it to All books;
  /// null when it didn't, or another was chosen since.
  ({AudioFilter? was})? _audioBefore;

  /// The books added on this phone and files waiting for the computer at
  /// the last build: a new one shows All books ([_audio]).
  Set<String>? _seenAdded;

  /// The large title has folded into the bar: no room left there for the
  /// computer's name beside the actions ("Lib…").
  final _collapsed = ValueNotifier(false);

  @override
  void initState() {
    super.initState();
    // 152dp large bar, 64dp folded.
    scroll.addListener(
      () => _collapsed.value = scroll.hasClients && scroll.offset > 88,
    );
  }

  @override
  void dispose() {
    super.dispose();
    _collapsed.dispose();
  }

  // ---- the books on this phone ---------------------------------------------

  ({List<DocSummary> library, List<DocSummary> local, List<DocSummary> all})?
  _allMemo;

  /// The books on this phone: its own, then the computer's sent here.
  List<DocSummary> _allDocs(Deps deps) {
    final library = deps.downloads.library.docs;
    final local = deps.downloads.local.docs;
    final memo = _allMemo;
    if (memo != null &&
        identical(memo.library, library) &&
        identical(memo.local, local)) {
      return memo.all;
    }
    final all = [...local, ...library];
    _allMemo = (library: library, local: local, all: all);
    return all;
  }

  @override
  Future<void> resume(Deps deps, DocSummary d, {bool autoplay = false}) =>
      LocalBooks.owns(d.id)
      ? _openLocal(deps, d)
      : super.resume(deps, d, autoplay: autoplay);

  Future<void> _openLocal(Deps deps, DocSummary d) async {
    if (deps.player?.phoneVoices == null) return;
    if (!await hasPhoneVoice(deps, d) || !mounted) return;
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
      if (mounted) say(e.message);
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

  /// Whether (nearly) all of [docId]'s audio from the computer is on this
  /// phone: its whole file, or 95% of its parts. Then the phone voice has
  /// next to nothing to read.
  bool _hasFullAudio(Deps deps, String docId) {
    if (LocalBooks.owns(docId)) return false;
    if (downloadFor(deps, docId) != null) return true;
    final b = deps.downloads.books[docId];
    if (b == null) return false;
    final p = b.shown;
    // Being saved again in another voice: the whole book in the old one
    // still plays meanwhile.
    return b.isComplete || b.replacing || (p.total > 0 && p.fraction >= .95);
  }

  /// Where a book in the Library stands, for the top of its menu.
  String _phoneState(Deps deps, DocSummary d) {
    if (LocalBooks.owns(d.id)) {
      return "Added on this phone, read by the phone's own voice";
    }
    final dm = deps.downloads;
    final b = dm.books[d.id];
    final audio = downloadFor(deps, d.id) != null || (b?.isComplete ?? false)
        ? 'Its audio is on this phone'
        : (b?.hasPlayable ?? false) || dm.chaptersFile(d.id) != null
        ? 'Some of its audio is on this phone'
        : 'Read by the phone voice without your computer';
    return [
      d.finished ? 'Finished' : progressText(d),
      coming(deps, d.id) ?? audio,
    ].join(' · ');
  }

  /// The file of a book added on this phone, to send to the computer.
  BookFile _localFile(LocalBooks local, DocSummary d) => (
    path: local.bookFile(d.id).path,
    name: d.filename,
    mime: (bookFormat(d.filename) ?? BookFormat.epub).mime,
  );

  /// The menu of a book in the Library.
  Future<void> _phoneMenu(Deps deps, DocSummary d) async {
    final dm = deps.downloads;
    final local = LocalBooks.owns(d.id);
    final b = dm.books[d.id];
    final connected = deps.app.isConnected;
    // A file being made or sent, to stop, retry or forget.
    final export = deps.tracker.exports
        .where((e) => e.docId == d.id && (e.isRunning || e.isFailed))
        .firstOrNull;
    final transfer = dm.active.values
        .where((x) => x.docId == d.id && x.status == ActiveStatus.failed)
        .firstOrNull;
    final failed = (export?.isFailed ?? false) || transfer != null;
    // It was deleted on the computer: asking again can't help.
    final again = failed && !(transfer?.gone ?? false);
    final actions = [
      if (!local && connected && d.isReady)
        d.finished ? PhoneBookAction.unfinish : PhoneBookAction.finish,
      if (!local && b != null && !b.isComplete)
        dm.sentAll(d.id)
            ? PhoneBookAction.getRest
            : dm.isPaused(d.id)
            ? PhoneBookAction.resume
            : PhoneBookAction.pause,
      if (export != null && export.isRunning) PhoneBookAction.stopFile,
      if (again) PhoneBookAction.retryFile,
      if (failed) PhoneBookAction.dismissFile,
      if (connected)
        if (d.learning) ...[
          PhoneBookAction.translation,
          PhoneBookAction.unlearn,
        ] else if (d.isReady)
          PhoneBookAction.learn,
      PhoneBookAction.collections,
      if (local && deps.app.isPaired) PhoneBookAction.send,
      PhoneBookAction.remove,
    ];
    final a = await showPhoneBookMenu(
      context,
      d,
      state: _phoneState(deps, d),
      actions: actions,
    );
    if (a == null || !mounted) return;
    switch (a) {
      case PhoneBookAction.finish:
      case PhoneBookAction.unfinish:
        final finish = a == PhoneBookAction.finish;
        try {
          await deps.app.api!.setFinished(d.id, finish);
        } catch (e) {
          deps.app.noteTransportError(e);
          if (mounted) say(noComputerText);
          return;
        }
        if (!mounted) return;
        say(finish ? 'Marked as finished' : 'Marked as unfinished');
        unawaited(load());
      case PhoneBookAction.getRest:
        await dm.resumeBook(d.id);
        if (!mounted) return;
        say(
          deps.app.isConnected
              ? 'Your computer prepares the rest of it'
              : 'The rest comes when your computer is in reach',
        );
      case PhoneBookAction.pause:
        // It may have come in while the menu was open.
        if (dm.books[d.id]?.isComplete ?? true) {
          return say('It is all on this phone already');
        }
        await dm.pauseBook(d.id);
        if (mounted) say('Download paused');
      case PhoneBookAction.resume:
        await dm.resumeBook(d.id);
        if (!mounted) return;
        say(
          deps.app.isConnected
              ? 'Download resumed'
              : 'It goes on when your computer is in reach',
        );
      case PhoneBookAction.learn when local:
        return learnWith(deps, file: _localFile(dm.local, d));
      case PhoneBookAction.learn:
      case PhoneBookAction.translation:
        return learnWith(deps, book: d);
      case PhoneBookAction.unlearn:
        return unlearn(deps, d);
      case PhoneBookAction.collections:
        await addToCollection(deps, [d]);
      case PhoneBookAction.stopFile:
        final e = export!;
        final stop = await confirmStopExport(
          context,
          message: e.message,
          stage: e.stage,
          fraction: e.fraction,
        );
        if (!stop) return;
        await deps.tracker.cancel(e.jobId);
        if (mounted && deps.tracker.isTracked(e.jobId)) say(noComputerText);
      case PhoneBookAction.retryFile:
        if (transfer != null) {
          await dm.retry(transfer.exportId);
        } else if (!await deps.tracker.retry(export!.jobId) && mounted) {
          say(noComputerText);
        }
      case PhoneBookAction.dismissFile:
        if (transfer != null) {
          dm.cancel(transfer.exportId);
          deps.tracker.dismiss(transfer.exportId);
        } else {
          deps.tracker.dismiss(export!.jobId);
        }
      case PhoneBookAction.send:
        final f = _localFile(dm.local, d);
        final problem = await deps.uploads.enqueue(
          f.path,
          name: f.name,
          mime: f.mime,
          opened: true,
        );
        if (mounted) say(problem ?? deps.uploads.addedMessage([d.filename]));
      case PhoneBookAction.remove:
        if (!await confirmRemoveFromPhone(
          context,
          d,
          onComputer: !local,
          gone: !local && goneFromComputer(deps, computer, d.id),
        )) {
          return;
        }
        final host = deps.player;
        await closeDeleted(host, (x) => x.docId == d.id);
        if (local) {
          host?.bookmarks?.removeBook(d.id);
          await host?.store.removePosition(PlayerHost.streamId(d.id));
          await dm.local.remove(d.id);
          try {
            dm.collections.forgetBook(d.id);
          } catch (_) {} // stays in them unseen
        } else {
          await dm.removeFromPhone(d.id);
        }
        if (mounted) say('Removed from this phone');
    }
  }

  /// The Library is small, and a file can start coming any time: its cards
  /// always follow. A book added here has nothing to come.
  @override
  bool followsProgress(Deps deps, String docId) => !LocalBooks.owns(docId);

  @override
  /// A book in the Library: a tap plays it, holding it (or ⋯) shows what
  /// can be done with it on this phone.
  Widget card(Deps deps, DocSummary d, {required bool showSeries}) {
    void menu() => unawaited(_phoneMenu(deps, d));
    return DocCard(
      doc: d,
      showSeries: showSeries,
      // A book added here is not on the computer: until it is started, its
      // card says so.
      status: LocalBooks.owns(d.id)
          ? (d.startedOnPhone ? null : 'Only on this phone')
          : coming(deps, d.id),
      onMore: menu,
      onTap: () => resume(deps, d),
      longPressHint: 'show the menu',
      onLongPress: menu,
    );
  }

  /// A file on its way to the computer, as a book: its name on a plain
  /// cover, and on the meta line what is happening to it.
  Widget _sendingTile(Deps deps, UploadItem i) {
    final dot = i.name.lastIndexOf('.');
    final doc = DocSummary(
      id: 'sending:${i.id}',
      title: dot > 0 ? i.name.substring(0, dot) : i.name,
      filename: i.name,
      format: bookFormat(i.name)?.name ?? '',
      status: 'ready',
      hasCover: false,
    );
    final reading = _reading[i.id];
    void menu() => unawaited(_sendingMenu(deps, i, doc));
    return DocCard(
      key: Key('sending-${i.id}'),
      doc: doc,
      status: reading != null
          ? 'Reading… ${(reading * 100).round()}%'
          : deps.uploads.shortStatus(i),
      onMore: menu,
      onTap: menu,
      longPressHint: 'show the menu',
      onLongPress: menu,
    );
  }

  Future<void> _sendingMenu(Deps deps, UploadItem i, DocSummary doc) async {
    final uploads = deps.uploads;
    final waits =
        i.status == UploadStatus.queued || i.status == UploadStatus.failed;
    final a = await showUploadMenu(
      context,
      doc,
      detail: uploads.longStatus(i),
      actions: [
        if (i.status == UploadStatus.failed) UploadAction.retry,
        // Read here what the computer can't take now.
        if (waits &&
            deps.player?.phoneVoices != null &&
            !uploads.app.isConnected &&
            !_reading.containsKey(i.id) &&
            LocalBooks.reads(bookFormat(i.name)))
          UploadAction.readHere,
        if (waits) UploadAction.cancel,
      ],
    );
    if (a == null || !mounted) return;
    switch (a) {
      case UploadAction.retry:
        await uploads.retry(i);
      case UploadAction.readHere:
        await _readHere(deps, i);
      case UploadAction.cancel:
        await uploads.remove(i);
    }
  }

  List<Widget> _sections(Deps deps, List<DocSummary> all) {
    final (:docs, :times, :key) = listened(deps, all);
    final searched = query.trim();
    final searching = searched.isNotEmpty;
    final fullAudio = {
      for (final d in all)
        if (_hasFullAudio(deps, d.id)) d.id,
    };
    final audio = _audioFilter(deps, fullAudio);
    final shelf = activeShelf(deps);
    final offline = !deps.app.isConnected;
    final audioCounts = {
      for (final f in AudioFilter.values)
        f: f == AudioFilter.all
            ? docs.length
            : docs
                  .where((d) => f.admits(full: fullAudio.contains(d.id)))
                  .length,
    };
    // A search looks through every book on the phone, whatever the audio.
    final heard = audio == AudioFilter.all || searching
        ? docs
        : [
            for (final d in docs)
              if (audio.admits(full: fullAudio.contains(d.id))) d,
          ];
    final inView = showBooks(
      heard,
      key: Object.hash(key, audio, Object.hashAllUnordered(fullAudio)),
      shelf: shelf,
      times: times,
    );
    // Files on their way to the computer lead "All" (not a shelf: the
    // computer hasn't read them yet), and a search finds them by name.
    final q = foldForSearch(searched);
    final sending = shelf != null || audio != AudioFilter.all
        ? const <UploadItem>[]
        : [
            for (final i in deps.uploads.waiting)
              if (q.isEmpty || foldForSearch(i.name).contains(q)) i,
          ];
    // Continue goes with the audio filter, not with a shelf.
    final cont = searching || shelf != null
        ? const <DocSummary>[]
        : continueDocs(heard, phoneTimes: times, limit: 10);
    if (searching && shown.isEmpty && sending.isEmpty) {
      return [
        note(
          'No books on this phone match "$searched".',
          key: const Key('no-matches'),
        ),
      ];
    }
    return [
      SliverToBoxAdapter(
        child: ShelfChips(
          docs: heard,
          // Beside the audio filter: a book to learn with is there for
          // its text and translation first.
          learning: shelf == shelfLearning
              ? null
              : docs.where((d) => d.learning).length,
          collections: collections,
          queued: computer.queuedIds,
          onManage: () => unawaited(manageCollections(deps)),
          audio: DropdownChip<AudioFilter>(
            key: const Key('audio-filter'),
            options: [
              for (final f in AudioFilter.values)
                DropdownChipOption(
                  f,
                  f.label,
                  description: f.description,
                  count: audioCounts[f],
                ),
            ],
            value: audio,
            onChanged: (v) => setState(() {
              _audio = v;
              _audioBefore = null;
            }),
          ),
          value: shelf,
          onChanged: (v) => setState(() {
            if (v == shelfLearning) {
              _audioBefore = (was: _audio);
              _audio = AudioFilter.all;
            } else if (_audioBefore case final b?) {
              _audio = b.was;
              _audioBefore = null;
            }
            this.shelf = v;
          }),
        ),
      ),
      if (shelf == shelfLearning && !offline) addLearningBook(deps),
      if ((shelf != null || audio != AudioFilter.all) && inView.isEmpty)
        note(switch ((shelf, audio)) {
          (null, AudioFilter.full) =>
            'No book on this phone has all its audio yet.',
          (null, AudioFilter.partial) =>
            'Every book on this phone has all its audio.',
          _ => 'No books on this shelf.',
        }, key: const Key('empty-shelf')),
      if (cont.isNotEmpty) ...[
        const SliverToBoxAdapter(child: SectionHeader('Continue')),
        SliverToBoxAdapter(
          child: ContinueRail(
            docs: cont,
            onTap: (d) => resume(deps, d),
            onLongPress: (d) => unawaited(_phoneMenu(deps, d)),
          ),
        ),
        // What the grid below holds: the books in the audio filter.
        SliverToBoxAdapter(
          child: SectionHeader(
            audio != AudioFilter.all ? audio.label : 'All books',
            count: sending.length + shown.length,
          ),
        ),
      ],
      ...bookGrid(
        first: sending.length,
        firstCard: (i) => _sendingTile(deps, sending[i]),
      ),
    ];
  }

  /// The audio filter now. The Library opens on the books with all their
  /// audio ([fullAudio]), when it has any. A book just added here (read by
  /// the phone voice) or on its way to the computer must not land out of
  /// sight: the filter goes to All books.
  AudioFilter _audioFilter(Deps deps, Set<String> fullAudio) {
    final added = {
      for (final d in deps.downloads.local.docs) d.id,
      for (final u in deps.uploads.waiting) 'upload:${u.id}',
    };
    final seen = _seenAdded;
    _seenAdded = added;
    final now =
        _audio ?? (fullAudio.isEmpty ? AudioFilter.all : AudioFilter.full);
    if (seen != null &&
        now == AudioFilter.full &&
        added.any((a) => !seen.contains(a))) {
      return _audio = AudioFilter.all;
    }
    return now;
  }

  /// What the Library shows with no books in it.
  Widget _phoneEmpty(Deps deps) => !deps.app.isPaired
      ? ErrorState(
          key: const Key('library-no-books'),
          icon: Icons.menu_book_outlined,
          title: 'No books yet',
          message:
              "Add an EPUB or PDF and Android's own voice reads it. "
              'Other files, and scans, need Kotoba on a computer.',
          actionLabel: 'Add a book',
          onAction: pick,
          secondaryLabel: 'Pair with your computer',
          onSecondary: () => openPairScreen(context),
        )
      : ErrorState(
          key: const Key('library-empty'),
          icon: Icons.menu_book_outlined,
          title: 'No books on this phone yet',
          message:
              "Get books from your computer: tap its name at the top. Or "
              "add an EPUB or PDF and the phone's own voice reads it.",
          actionLabel: 'Get books from your computer',
          onAction: () => openComputerBooks(context),
          secondaryLabel: 'Add a book',
          onSecondary: pick,
        );

  @override
  List<Widget> actions(Deps deps) => [
    // Below 360dp the computer's name would push the actions off.
    ValueListenableBuilder(
      valueListenable: _collapsed,
      builder: (_, collapsed, _) => ConnectionDot(
        showName: MediaQuery.sizeOf(context).width >= 360 && !collapsed,
        onTap: () => openComputerBooks(context),
      ),
    ),
    IconButton(
      key: const Key('send-book'),
      tooltip: 'Add a book',
      icon: const Icon(Icons.add_rounded),
      onPressed: pick,
    ),
  ];

  @override
  List<Widget> slivers(Deps deps) {
    final docs = _allDocs(deps);
    final sending = deps.uploads.waiting;
    return [
      SliverToBoxAdapter(
        child: ValueListenableBuilder(
          valueListenable: deps.downloads.local.importing,
          builder: (context, now, _) => now == null || _reading.isNotEmpty
              ? const SizedBox.shrink()
              : Padding(
                  padding: const EdgeInsets.fromLTRB(
                    Space.s7,
                    0,
                    Space.s7,
                    Space.s7,
                  ),
                  child: ImportingBook(now),
                ),
        ),
      ),
      if (docs.isNotEmpty)
        ..._sections(deps, docs)
      // With no books to list, the files on their way are the library for
      // now (with books, they lead its grid).
      else if (sending.isNotEmpty)
        grid(context, sending.length, (i, _) => _sendingTile(deps, sending[i]))
      else if (deps.downloads.local.importing.value == null)
        SliverFillRemaining(hasScrollBody: false, child: _phoneEmpty(deps)),
    ];
  }
}
