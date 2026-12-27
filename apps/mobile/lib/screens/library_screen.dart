import 'dart:async';

import 'package:flutter/material.dart';

import '../app.dart';
import '../state/phone_voices.dart';
import '../epub/zip_file.dart' show EpubProblem;
import '../protocol/models.dart';
import '../state/app_state.dart';
import '../state/computer_library.dart';
import '../state/download_manager.dart' show ActiveStatus;
import '../state/chunk_downloader.dart' show BookDownloader, BookDownloadStatus;
import '../state/local_books.dart';
import '../state/add_books.dart';
import 'start_screen.dart';
import '../state/upload_manager.dart';
import '../storage/stores.dart';
import '../logic/history.dart';
import '../logic/library_view.dart';
import '../logic/prepare_estimate.dart' show languageName;
import '../player/left_off_text.dart' show phoneProgress;
import '../player/logic/sync_decision.dart' show parseDesktopTime;
import '../player/player_entry.dart';
import '../player/player_host.dart' show PlayerHost;
import '../player/player_store.dart' show SavedPosition;
import '../theme/tokens.dart';
import '../widgets/connection_banner.dart';
import '../widgets/cover.dart';
import '../storage/download.dart';
import '../widgets/doc_card.dart';
import '../widgets/error_state.dart';
import '../widgets/prepare_sheet.dart';
import '../widgets/skeleton.dart';
import 'book_menu.dart';
import 'learning_pair_screen.dart';
import 'translation_screen.dart';
import '../ui/ui.dart';
import '../widgets/confirm_stop.dart';
import 'home_shell.dart' show homeTab, kDownloadsTab, kLibraryTab;

/// Which books a [LibraryScreen] lists (#344).
enum LibraryKind {
  /// The Library: the books on this phone, the same with the computer in
  /// reach or not. Added here, or sent from the computer.
  phone,

  /// The computer's library, to get books from: a page that slides down
  /// from the computer's name in the Library's bar.
  computer,
}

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

/// Slides the computer's books down over the screen, to pick books to get
/// (they are followed in Downloads).
Future<void> openComputerBooks(BuildContext context) async {
  final computer = ComputerScope.maybeOf(context);
  // Only from the top: a second tap while it slides down opens no second
  // page (the first is above this one already).
  if (computer == null || ModalRoute.of(context)?.isCurrent == false) return;
  await showTopSheet<void>(
    context,
    builder: (_) =>
        LibraryScreen(kind: LibraryKind.computer, computer: computer),
  );
}

class LibraryScreen extends StatefulWidget {
  const LibraryScreen({
    super.key,
    this.kind = LibraryKind.phone,
    required this.computer,
  });
  final LibraryKind kind;

  /// The computer's books, shared by both tabs.
  final ComputerLibrary computer;

  @override
  State<LibraryScreen> createState() => _LibraryScreenState();
}

class _LibraryScreenState extends State<LibraryScreen> {
  bool _searching = false;
  String _query = '';
  LibrarySort _sort = LibrarySort.recent;
  String? _shelf;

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

  bool get _phone => widget.kind == LibraryKind.phone;
  ComputerLibrary get _computer => widget.computer;
  List<PhoneCollection> get _collections => _computer.collections;
  DesktopQueue? get _queue => _computer.queue;

  /// The last filtered and sorted lists, and what they were made from.
  ({int key, List<DocSummary> inView, List<DocSummary> shown})? _memo;

  /// The books the screen works with (see [_sections]) and their inputs.
  ({int key, List<DocSummary> docs})? _docsMemo;

  /// Selection mode (the computer's books: hold one): taps toggle books
  /// instead of opening them, and the action bar offers Send to phone,
  /// Prepare and the rest.
  bool _selecting = false;
  final Set<String> _selected = {};

  /// The books the grid shows right now, for Select all.
  List<DocSummary> _shown = const [];
  final _scroll = ScrollController();

  /// The large title has folded into the bar: no room left there for the
  /// computer's name beside the actions ("Lib…").
  final _collapsed = ValueNotifier(false);

  @override
  void initState() {
    super.initState();
    // 152dp large bar, 64dp folded.
    _scroll.addListener(
      () => _collapsed.value = _scroll.hasClients && _scroll.offset > 88,
    );
    // The computer's page follows its queue while it shows.
    if (!_phone) {
      _computer.watchQueue = true;
      if (_computer.app.isConnected) unawaited(_computer.loadQueue());
    }
  }

  /// From the computer's page: back to the shell, on Downloads, where what
  /// was asked for is followed.
  void _toDownloads() {
    if (!_phone && mounted) Navigator.of(context).maybePop();
    homeTab.value = kDownloadsTab;
  }

  final _searchCtl = TextEditingController();

  @override
  void dispose() {
    if (!_phone) _computer.watchQueue = false;
    _scroll.dispose();
    _collapsed.dispose();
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

  Future<void> _load() => _computer.load();

  /// Tapping a book opens it in the player where you left off ([autoplay]:
  /// and plays it): the downloaded file when there is one, else what is
  /// saved plus streaming, else a stream while connected, else the phone
  /// voice. A book that cannot play says why.
  Future<void> _resume(Deps deps, DocSummary d, {bool autoplay = false}) async {
    if (LocalBooks.owns(d.id)) return _openLocal(deps, d);
    final dl = _downloadFor(deps, d.id);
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
    if (deps.player != null && dl == null && d.isReady) {
      final saved = deps.downloads.books[d.id];
      final hasAudio = saved != null && saved.hasPlayable;
      final phone = !hasAudio && _phoneCanRead(deps, d.id);
      if (phone && !await _hasPhoneVoice(deps, d)) return;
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
    _cannotPlay(deps, d);
  }

  /// A book played from the computer's books: it starts at once, and is in the
  /// Library from now on (#344).
  Future<void> _play(Deps deps, DocSummary d) async {
    if (!d.isReady || !deps.app.isConnected) return _cannotPlay(deps, d);
    final dm = deps.downloads;
    unawaited(dm.library.add(d));
    unawaited(dm.texts.fetch(d));
    await _resume(deps, d, autoplay: true);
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
        messageSnackBar(
          problem.message(language),
          key: const Key('no-phone-voice'),
          actionLabel: 'Voices',
          onAction: () => unawaited(voices.openSettings()),
        ),
      );
    return false;
  }

  // ---- the books on this phone ---------------------------------------------

  ({List<DocSummary> library, List<DocSummary> local, List<DocSummary> all})?
  _allMemo;

  /// The books this screen lists: on the phone (its own, then the
  /// computer's sent here), or the computer's.
  List<DocSummary>? _allDocs(Deps deps) {
    if (!_phone) return _computer.docs;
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

  /// What is coming to this phone for the computer's book [docId], for its
  /// card ("Downloading 40%"); null when nothing is.
  String? _coming(Deps deps, String docId) {
    final dm = deps.downloads;
    for (final a in dm.active.values) {
      if (a.docId != docId) continue;
      if (a.status == ActiveStatus.failed) return 'Download stopped';
      final f = a.fraction;
      return f == null ? 'Downloading…' : 'Downloading ${(f * 100).round()}%';
    }
    final b = dm.books[docId];
    if (b != null && !b.isComplete && !dm.sentAll(docId)) {
      final p = b.shown;
      return switch (b.status) {
        BookDownloadStatus.paused => 'Download paused',
        BookDownloadStatus.queued => 'Waiting to download',
        BookDownloadStatus.offline => 'Waiting for your computer',
        BookDownloadStatus.storageFull => 'This phone is full',
        BookDownloadStatus.waiting => 'Being prepared on your computer',
        _ =>
          p.total == 0
              ? 'Downloading…'
              : 'Downloading ${(p.fraction * 100).round()}%',
      };
    }
    for (final e in deps.tracker.exports) {
      if (e.docId != docId) continue;
      if (e.isRunning) {
        return 'Making a file on computer ${percentLabel(e.fraction)}';
      }
      if (e.isFailed) return "Couldn't make the file";
    }
    return null;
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

  /// Whether (nearly) all of [docId]'s audio from the computer is on this
  /// phone: its whole file, or 95% of its parts. Then the phone voice has
  /// next to nothing to read.
  bool _hasFullAudio(Deps deps, String docId) {
    if (LocalBooks.owns(docId)) return false;
    if (_downloadFor(deps, docId) != null) return true;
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
      final t = deps.translation;
      return [
        "Added on this phone, read by the phone's own voice",
        if (t?.of(d.id) case final how?)
          t!.active == d.id
              ? '${t.done} of ${t.total} sentences in ${languageName(how.to)}'
              : 'With a translation into ${languageName(how.to)}',
      ].join(' · ');
    }
    final dm = deps.downloads;
    final b = dm.books[d.id];
    final audio = _downloadFor(deps, d.id) != null || (b?.isComplete ?? false)
        ? 'Its audio is on this phone'
        : (b?.hasPlayable ?? false) || dm.chaptersFile(d.id) != null
        ? 'Some of its audio is on this phone'
        : 'Read by the phone voice without your computer';
    return [
      d.finished ? 'Finished' : progressText(d),
      _coming(deps, d.id) ?? audio,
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
    final failed = (export?.isFailed ?? false) || transfer != null
        ? (export, transfer)
        : null;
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
      if (failed != null) PhoneBookAction.retryFile,
      if (export != null && export.isFailed) PhoneBookAction.dismissFile,
      if (connected)
        if (d.learning) ...[
          PhoneBookAction.translation,
          PhoneBookAction.unlearn,
        ] else if (d.isReady)
          PhoneBookAction.learn,
      if (local && deps.translation != null) PhoneBookAction.translateHere,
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
          if (mounted) _say(_noComputer);
          return;
        }
        if (!mounted) return;
        _say(finish ? 'Marked as finished' : 'Marked as unfinished');
        unawaited(_load());
      case PhoneBookAction.getRest:
        await dm.resumeBook(d.id);
        if (mounted) _say('Your computer prepares the rest of it');
      case PhoneBookAction.pause:
        await dm.pauseBook(d.id);
      case PhoneBookAction.resume:
        await dm.resumeBook(d.id);
      case PhoneBookAction.learn when local:
        return _learnWith(deps, file: _localFile(dm.local, d));
      case PhoneBookAction.learn:
      case PhoneBookAction.translation:
        return _learnWith(deps, book: d);
      case PhoneBookAction.unlearn:
        return _unlearn(deps, d);
      case PhoneBookAction.stopFile:
        final e = export!;
        final stop = await confirmStopExport(
          context,
          message: e.message,
          stage: e.stage,
          fraction: e.fraction,
        );
        if (stop) await deps.tracker.cancel(e.jobId);
      case PhoneBookAction.retryFile:
        if (transfer != null) {
          await dm.retry(transfer.exportId);
        } else if (!await deps.tracker.retry(export!.jobId) && mounted) {
          _say(_noComputer);
        }
      case PhoneBookAction.dismissFile:
        deps.tracker.dismiss(export!.jobId);
      case PhoneBookAction.translateHere:
        return openTranslation(context, book: d);
      case PhoneBookAction.send:
        final f = _localFile(dm.local, d);
        final problem = await deps.uploads.enqueue(
          f.path,
          name: f.name,
          mime: f.mime,
          opened: true,
        );
        if (mounted) _say(problem ?? deps.uploads.addedMessage([d.filename]));
      case PhoneBookAction.remove:
        if (!await confirmRemoveFromPhone(context, d, onComputer: !local)) {
          return;
        }
        final host = deps.player;
        final preview = host?.preview;
        if (preview?.download.docId == d.id) await host!.dropPreview(preview!);
        if (host?.current?.download.docId == d.id) await host!.close();
        if (local) {
          host?.bookmarks?.removeBook(d.id);
          await host?.store.removePosition(PlayerHost.streamId(d.id));
          await dm.local.remove(d.id);
        } else {
          await dm.removeFromPhone(d.id);
        }
        if (mounted) _say('Removed from this phone');
    }
  }

  void _cannotPlay(Deps deps, DocSummary d) {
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

  /// Selection mode is for what the computer does with books.
  bool get _canSelect => !_phone && Deps.of(context).app.isConnected;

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
    final ids = _shown.map((d) => d.id);
    if (_shown.isNotEmpty && ids.every(_selected.contains)) {
      _selected.removeAll(ids);
    } else {
      _selected.addAll(ids);
    }
  });

  /// Whether [docId] is in this phone's Library.
  bool _onPhone(Deps deps, String docId) =>
      deps.downloads.library.contains(docId);

  /// Whether the whole of [docId]'s audio is on this phone, or on its way.
  bool _audioComing(Deps deps, String docId) {
    if (_downloadFor(deps, docId) != null) return true;
    final dm = deps.downloads;
    final b = dm.books[docId];
    return b != null && (b.isComplete || (b.prepare && !dm.isPaused(docId)));
  }

  List<DocSummary> _selectedReady() => [
    for (final d in _computer.docs ?? const <DocSummary>[])
      if (_selected.contains(d.id) && d.isReady) d,
  ];

  /// "Send to phone" in selection mode.
  Future<void> _sendSelected(Deps deps) async {
    final ready = _selectedReady();
    if (ready.isEmpty) {
      _say('None of these books is ready yet');
      return;
    }
    _exitSelecting();
    await _send(deps, ready);
  }

  /// Sends [docs] to this phone: their text and the audio made so far.
  Future<void> _send(Deps deps, List<DocSummary> docs) async {
    for (final d in docs) {
      await deps.downloads.sendToPhone(d);
    }
    if (!mounted) return;
    final n = docs.length;
    _say(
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
      _say('None of these books is ready to prepare yet');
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
    unawaited(_load());
    String books(int n) => n == 1 ? '1 book' : '$n books';
    final n = choice.count;
    final parts = [
      sending > 0
          ? 'Preparing ${books(n)}; ${n == 1 ? 'it comes' : 'they come'} to '
                'this phone when ready'
          : 'Preparing ${books(n)} on your computer',
      if (here > 0) '$here on this phone already',
    ];
    _say(
      parts.join(' · '),
      actionLabel: sending > 0 ? 'Downloads' : null,
      onAction: sending > 0 ? _toDownloads : null,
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

  Widget _tile(DocSummary d, {bool showSeries = false}) {
    final deps = Deps.of(context);
    final Widget Function() card = _phone
        ? () => _phoneTile(deps, d, showSeries)
        : () => _computerTile(deps, d, showSeries);
    if (LocalBooks.owns(d.id)) return card();
    // The Library is small, and a file can start coming any time: its cards
    // always follow. Among the computer's books only those on their way do.
    if (!_phone && !_isComing(deps, d.id)) return card();
    return ListenableBuilder(
      listenable: Listenable.merge([deps.downloads, deps.tracker]),
      builder: (_, _) => card(),
    );
  }

  /// A book in the Library: a tap plays it, holding it (or ⋯) shows what
  /// can be done with it on this phone.
  Widget _phoneTile(Deps deps, DocSummary d, bool showSeries) {
    void menu() => unawaited(_phoneMenu(deps, d));
    return DocCard(
      doc: d,
      showSeries: showSeries,
      // A book added here is not on the computer: until it is started, its
      // card says so.
      status: LocalBooks.owns(d.id)
          ? (d.startedOnPhone ? null : 'Only on this phone')
          : _coming(deps, d.id),
      onMore: menu,
      onTap: () => _resume(deps, d),
      longPressHint: 'show the menu',
      onLongPress: menu,
    );
  }

  /// A book on the computer: marked when it is on this phone too.
  Widget _computerTile(Deps deps, DocSummary d, bool showSeries) => DocCard(
    doc: d,
    showSeries: showSeries,
    onPhone: _onPhone(deps, d.id),
    status:
        _coming(deps, d.id) ??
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

  /// A book pressed and held: selected when the computer is in reach (what
  /// selected books are for happens there), else it says so. Never left to
  /// the tap, which would open the book (#334).
  void _holdToSelect(String docId) {
    if (_canSelect) return _startSelecting(docId);
    _say('Selecting books needs your computer. Connect to it first.');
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

  void _say(String text, {String? actionLabel, VoidCallback? onAction}) =>
      showMessage(context, text, actionLabel: actionLabel, onAction: onAction);

  static const _noComputer =
      "Couldn't reach your computer. Check that Kotoba is open.";

  /// The book menu (the "⋯" under a cover) among the computer's books: the
  /// desktop card's menu, and Send to phone.
  Future<void> _bookMenu(Deps deps, DocSummary d) async {
    final q = _queue?.itemFor(d.id);
    final a = await showBookMenu(
      context,
      d,
      connected: deps.app.isConnected,
      queued: q,
      prepared: isPrepared(d, queued: _computer.queuedIds),
      onPhone: _onPhone(deps, d.id),
      audioOnPhone: _audioComing(deps, d.id),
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
          actionLabel: 'Undo',
          onAction: () async {
            if (await attempt(() => api.setFinished(d.id, !finish))) {
              unawaited(_load());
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
        await _send(deps, [d]);
        return;
      case BookMenuAction.learn:
      case BookMenuAction.translation:
        return _learnWith(deps, book: d);
      case BookMenuAction.unlearn:
        return _unlearn(deps, d);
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
        _computer.dropDocs({d.id});
        _say('Moved to the Trash on your computer');
    }
    if (mounted) unawaited(_load());
  }

  /// Selection mode's More: Mark as finished or unfinished, Remove from
  /// queue, Re-extract text and Delete for every selected book.
  Future<void> _moreSelected(Deps deps) async {
    final api = deps.app.api;
    if (api == null) return;
    final docs = [
      for (final d in _shown)
        if (_selected.contains(d.id)) d,
    ];
    if (docs.isEmpty) return;
    final queued = _computer.queuedIds;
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
      if (mounted) _say(_noComputer);
      unawaited(_load());
      return;
    }
    if (!mounted) return;
    if (a == SelectionMoreAction.delete) {
      _computer.dropDocs({for (final d in docs) d.id});
    }
    _exitSelecting();
    _say(switch (a) {
      SelectionMoreAction.finish => '${books(done)} marked as finished',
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

  /// Adds a book to learn a language with, or shows [book]'s translation.
  /// [file] is a book only the phone has.
  Future<void> _learnWith(Deps deps, {DocSummary? book, BookFile? file}) async {
    final library = deps.downloads.library;
    Set<String> learned() => {
      for (final d in library.docs)
        if (d.learning) d.id,
    };
    final before = learned();
    final open = await showLearningPair(context, book: book, file: file);
    if (!mounted) return;
    await _load();
    if (!mounted) return;
    // A new one has no audio yet: it must not land out of sight.
    if (_phone && learned().difference(before).isNotEmpty) {
      setState(() => _audio = AudioFilter.all);
    }
    if (open == null) return;
    // As it is now: learning is on for it.
    final now = _computer.docs?.where((d) => d.id == open.id).firstOrNull;
    final doc = now ?? open;
    unawaited(library.add(doc));
    unawaited(deps.downloads.texts.fetch(doc));
    await _resume(deps, doc);
  }

  /// Takes [d] out of Learning; false when the computer couldn't be told.
  Future<void> _unlearn(Deps deps, DocSummary d) async {
    Future<bool> set(bool on) async {
      try {
        await deps.app.api!.setLearning(d.id, on);
      } catch (e) {
        deps.app.noteTransportError(e);
        if (mounted) _say(_noComputer);
        return false;
      }
      deps.player?.refreshLearning();
      if (mounted) unawaited(_load());
      return true;
    }

    if (!await set(false) || !mounted) return;
    _say(
      'Removed from Language learning',
      actionLabel: 'Undo',
      onAction: () => unawaited(set(true)),
    );
  }

  Future<void> _pick() async {
    final deps = Deps.of(context);
    if (deps.app.isPaired) {
      final what = await showAddBookMenu(
        context,
        connected: deps.app.isConnected,
        toComputer: !_phone,
      );
      if (what == null || !mounted) return;
      if (what == AddBookAction.learn) return _learnWith(deps);
    }
    final said = await pickBooks(
      deps.uploads,
      deps.downloads.local,
      toComputer: !_phone,
    );
    if (said != null) showAppMessage(said);
  }

  /// The file of the whole book; one with some chapters doesn't count.
  Download? _downloadFor(Deps deps, String docId) =>
      deps.downloads.bookFile(docId);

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
  /// the desktop, "On this phone" in the Library, where every book is).
  String? _activeShelf(Deps deps) {
    final s = _shelf;
    if ((s == shelfOnPhone || s == shelfPrepared) && _phone) return null;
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
    final listening = _phoneListening(deps, all);
    final phone = {
      for (final MapEntry(:key, :value) in listening.entries)
        key: value.position.updatedAt,
    };
    final searching = _query.trim().isNotEmpty;
    final fullAudio = _phone
        ? {
            for (final d in all)
              if (_hasFullAudio(deps, d.id)) d.id,
          }
        : const <String>{};
    // A book just added here (read by the phone voice) or on its way to the
    // computer must not land out of sight: the filter goes to All books.
    if (_phone) {
      final added = {
        for (final d in deps.downloads.local.docs) d.id,
        for (final u in deps.uploads.waiting) 'upload:${u.id}',
      };
      final seen = _seenAdded;
      _seenAdded = added;
      final effective =
          _audio ?? (fullAudio.isEmpty ? AudioFilter.all : AudioFilter.full);
      if (seen != null &&
          effective == AudioFilter.full &&
          added.any((a) => !seen.contains(a))) {
        _audio = AudioFilter.all;
      }
    }
    // The Library opens on the books with all their audio, when it has any.
    final audio = !_phone
        ? AudioFilter.all
        : _audio ?? (fullAudio.isEmpty ? AudioFilter.all : AudioFilter.full);
    final shelf = _activeShelf(deps);
    final offline = !deps.app.isConnected;
    final onPhone = _phone
        ? const <String>{}
        : {
            for (final d in all)
              if (_onPhone(deps, d.id)) d.id,
          };
    final phoneKey = Object.hashAllUnordered([
      for (final e in phone.entries) Object.hash(e.key, e.value),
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
    final docsKey = Object.hash(
      identityHashCode(all),
      offline,
      phoneKey,
      identityHashCode(_phoneProgress),
    );
    final docsMemo = _docsMemo;
    final List<DocSummary> docs;
    if (docsMemo != null && docsMemo.key == docsKey) {
      docs = docsMemo.docs;
    } else {
      docs = _withPhoneListening(all, listening, offline: offline);
      _docsMemo = (key: docsKey, docs: docs);
    }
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
    final queued = _computer.queuedIds;
    // Filtering and sorting a big library is redone only when an input
    // changed (a rebuild for the selection or a player tick reuses it).
    final key = Object.hashAll([
      docsKey,
      shelf,
      _query,
      _sort,
      Object.hashAllUnordered(queued),
      Object.hashAllUnordered(onPhone),
      Object.hashAllUnordered(fullAudio),
      audio,
    ]);
    final memo = _memo;
    final List<DocSummary> inView, shown;
    if (memo != null && memo.key == key) {
      (inView, shown) = (memo.inView, memo.shown);
    } else {
      inView = filterShelf(heard, shelf, onPhone: onPhone, queued: queued);
      shown = sortDocs(filterDocs(inView, _query), _sort, phoneTimes: phone);
      _memo = (key: key, inView: inView, shown: shown);
    }
    _shown = shown;
    // Files on their way to the computer lead the Library's "All" (not a
    // shelf: the computer hasn't read them yet), and a search finds them by
    // name.
    final q = _query.trim().toLowerCase();
    final sending = shelf != null || audio != AudioFilter.all || !_phone
        ? const <UploadItem>[]
        : [
            for (final i in deps.uploads.waiting)
              if (q.isEmpty || i.name.toLowerCase().contains(q)) i,
          ];
    // Continue goes with the audio filter, not with a shelf.
    final cont = !_phone || searching || shelf != null
        ? const <DocSummary>[]
        : continueDocs(heard, phoneTimes: phone, limit: 10);
    if (searching && shown.isEmpty && sending.isEmpty) {
      return [
        SliverToBoxAdapter(
          child: Padding(
            padding: const EdgeInsets.all(48),
            child: Center(
              child: Text(
                _phone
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
      SliverToBoxAdapter(
        child: _ShelfChips(
          docs: heard,
          // Beside the audio filter: a book to learn with is there for
          // its text and translation first.
          learning: _phone && shelf != shelfLearning
              ? docs.where((d) => d.learning).length
              : null,
          collections: _collections,
          onPhone: onPhone,
          queued: queued,
          audio: _phone
              ? DropdownChip<AudioFilter>(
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
                )
              : null,
          value: shelf,
          onChanged: (v) => setState(() {
            if (_phone && v == shelfLearning) {
              _audioBefore = (was: _audio);
              _audio = AudioFilter.all;
            } else if (_audioBefore case final b?) {
              _audio = b.was;
              _audioBefore = null;
            }
            _shelf = v;
          }),
          onManage: _phone || offline ? null : () => _manageCollections(deps),
        ),
      ),
      if (shelf == shelfLearning && !offline)
        SliverToBoxAdapter(
          child: Padding(
            padding: const EdgeInsets.fromLTRB(16, 12, 16, 8),
            child: Align(
              alignment: Alignment.centerLeft,
              child: OutlinedButton.icon(
                key: const Key('shelf-add-learning'),
                onPressed: () => _learnWith(deps),
                icon: const Icon(Icons.add_rounded),
                label: const Text('Add a language book'),
              ),
            ),
          ),
        ),
      if ((shelf != null || audio != AudioFilter.all) && inView.isEmpty)
        SliverToBoxAdapter(
          child: Padding(
            padding: const EdgeInsets.all(48),
            child: Center(
              child: Text(
                switch ((shelf, audio)) {
                  (null, AudioFilter.full) =>
                    'No book on this phone has all its audio yet.',
                  (null, AudioFilter.partial) =>
                    'Every book on this phone has all its audio.',
                  _ => 'No books on this shelf.',
                },
                key: const Key('empty-shelf'),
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
            onLongPress: (d) => unawaited(_phoneMenu(deps, d)),
          ),
        ),
        // What the grid below holds: the books in the audio filter.
        SliverToBoxAdapter(
          child: _SectionHeader(
            _phone && audio != AudioFilter.all ? audio.label : 'All books',
            trailing: '${sending.length + shown.length}',
          ),
        ),
      ],
      if (_grouped && sending.isNotEmpty)
        _grid(
          context,
          sending.length,
          (i, _) => _sendingTile(deps, sending[i]),
        ),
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
        _grid(
          context,
          sending.length + shown.length,
          (i, _) => i < sending.length
              ? _sendingTile(deps, sending[i])
              : _tile(shown[i - sending.length]),
        ),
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
          onAction: _pick,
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
          onSecondary: _pick,
        );

  /// What the computer's books page shows when it can't list the computer's books
  /// (null when it can).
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
        onRetry: _load,
        secondaryLabel: 'See the books on this phone',
        onSecondary: () => Navigator.of(context).maybePop(),
      );
    }
    final error = _computer.error;
    if (docs == null && error != null) {
      return Semantics(
        liveRegion: true,
        child: ErrorState(
          key: const Key('library-error'),
          title: "Couldn't load the library",
          message: error,
          onRetry: _load,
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
        onAction: _pick,
      );
    }
    return null;
  }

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
        _computer,
        deps.uploads,
        deps.downloads.phoneBooks,
        deps.downloads.library,
        deps.downloads.local,
        deps.downloads.local.importing,
        deps.downloads.texts,
        homeTab,
        ?deps.player,
        ?deps.player?.phoneVoices,
      ]),
      builder: (context, _) {
        final app = deps.app;
        // Lost the computer while selecting: nothing to do with them now.
        if (_selecting && !app.isConnected) {
          WidgetsBinding.instance.addPostFrameCallback((_) {
            if (mounted && _selecting) _exitSelecting();
          });
        }
        final sending = _phone ? deps.uploads.waiting : const <UploadItem>[];
        final docs = _allDocs(deps);
        final cs = Theme.of(context).colorScheme;
        final size = MediaQuery.sizeOf(context);
        final actions = <Widget>[
          // Below 360dp the computer's name would push the actions off.
          if (!_searching && _phone)
            ValueListenableBuilder(
              valueListenable: _collapsed,
              builder: (_, collapsed, _) => ConnectionDot(
                showName: size.width >= 360 && !collapsed,
                onTap: _phone ? () => openComputerBooks(context) : null,
              ),
            ),
          if (!_searching && _canSelect && (docs?.isNotEmpty ?? false))
            IconButton(
              key: const Key('select-button'),
              tooltip: 'Select books',
              icon: const Icon(Icons.checklist_rounded),
              onPressed: _startSelecting,
            ),
          if (!_searching && (_phone || app.isPaired))
            IconButton(
              key: const Key('send-book'),
              tooltip: _phone ? 'Add a book' : 'Send a book to your computer',
              icon: Icon(
                _phone ? Icons.add_rounded : Icons.upload_file_rounded,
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
        final problem = _phone ? null : _computerProblem(deps, docs);
        // Built before the app bar: it sets `_shown`, which Select all reads.
        final sections = problem != null || docs == null || docs.isEmpty
            ? const <Widget>[]
            : _sections(deps, docs);
        if (sections.isEmpty) _shown = const [];
        final n = _selected.length;
        final allSelected =
            _shown.isNotEmpty && _shown.every((d) => _selected.contains(d.id));
        final title = Text(
          _phone ? 'Library' : app.desktop?.name ?? 'Your computer',
        );
        // The computer's page goes back up the way it came.
        final Widget? close = _phone
            ? null
            : IconButton(
                key: const Key('computer-close'),
                tooltip: 'Close',
                icon: const Icon(Icons.expand_less_rounded),
                onPressed: () => Navigator.of(context).maybePop(),
              );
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
                  decoration: InputDecoration(
                    hintText: _phone
                        ? 'Search your books'
                        : "Search your computer's books",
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
                leading: close,
                title: title,
                actions: actions,
              )
            : SliverAppBar.large(
                pinned: true,
                leading: close,
                title: title,
                actions: actions,
              );
        final empty =
            _phone &&
            docs != null &&
            docs.isEmpty &&
            sending.isEmpty &&
            deps.downloads.local.importing.value == null;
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
                    onSend: () => _sendSelected(deps),
                    onPrepare: () => _prepareSelected(deps),
                    onMore: () => _moreSelected(deps),
                    onCollection: () => _collectSelected(deps),
                  )
                : null,
            body: RefreshIndicator(
              onRefresh: _load,
              child: CustomScrollView(
                controller: _scroll,
                physics: const AlwaysScrollableScrollPhysics(),
                slivers: [
                  bar,
                  if (!_phone &&
                      problem == null &&
                      _computer.error != null &&
                      docs != null)
                    SliverToBoxAdapter(
                      child: ListTile(
                        leading: Icon(
                          Icons.error_outline_rounded,
                          color: cs.error,
                        ),
                        title: Text(_computer.error!),
                        trailing: TextButton(
                          onPressed: _load,
                          child: const Text('Try again'),
                        ),
                      ),
                    ),
                  if (_phone)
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
                  // With no books to list, the files on their way are the
                  // library for now (with books, they lead its grid).
                  if (sending.isNotEmpty && sections.isEmpty)
                    _grid(
                      context,
                      sending.length,
                      (i, _) => _sendingTile(deps, sending[i]),
                    ),
                  if (problem != null)
                    SliverFillRemaining(hasScrollBody: false, child: problem)
                  else if (empty)
                    SliverFillRemaining(
                      hasScrollBody: false,
                      child: _phoneEmpty(deps),
                    )
                  else if (docs == null)
                    _skeleton()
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
    this.audio,
    this.learning,
    this.onManage,
  });

  /// How many books the Learning shelf has, when that isn't counted in
  /// [docs].
  final int? learning;

  /// In the Library: the audio filter, leading the row in place of All
  /// (the shelves filter within it).
  final Widget? audio;

  /// The smart shelves. The Library leaves out Prepared (made on the
  /// computer): what counts there is Full audio, on the phone.
  List<(String, String)> get _smart => audio == null
      ? smartShelves
      : [
          for (final s in smartShelves)
            if (s.$1 != shelfPrepared) s,
        ];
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
      for (final (k, _) in _smart) k,
      for (final c in collections) collectionShelf(c.id),
    ];
    for (final d in docs) {
      for (final k in keys) {
        if (inShelf(d, k, onPhone: onPhone, queued: queued)) {
          counts[k] = (counts[k] ?? 0) + 1;
        }
      }
    }
    if (learning case final n?) counts[shelfLearning] = n;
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
          if (audio case final a?)
            Padding(padding: const EdgeInsets.only(right: 8), child: a)
          else
            chip(null, 'All'),
          if (onPhone.isNotEmpty) chip(shelfOnPhone, 'On this phone'),
          // An empty smart shelf ("Prepared 0") is only noise; a
          // collection, made by hand, stays.
          for (final (key, label) in _smart)
            if ((counts[key] ?? 0) > 0 || value == key) chip(key, label),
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
              borderRadius: BorderRadius.circular(Radii.lg),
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
                    borderRadius: BorderRadius.circular(Radii.xs),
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

/// A book's newest listening position on this phone, and what to read its
/// timeline from.
typedef _PhoneListening = ({
  Download download,
  SavedPosition position,
  BookDownloader? parts,
});
