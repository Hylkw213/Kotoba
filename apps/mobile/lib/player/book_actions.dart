import 'dart:async';

import 'package:flutter/material.dart';

import '../app_message.dart';
import '../deps.dart';
import '../logic/export_chapters.dart';
import '../logic/labels.dart';
import '../logic/library_cache.dart';
import '../protocol/models.dart';
import 'bookmarks_section.dart';
import '../state/chunk_downloader.dart' show BookDownloadStatus;
import '../state/home_tab.dart';
import '../state/export_tracker.dart';
import '../state/local_books.dart';
import '../widgets/chapters_sheet.dart';
import 'player_controller.dart';
import '../ui/ui.dart';
import '../theme/tokens.dart';

/// What the player's overflow menu can do for the book it is playing (there
/// is no separate book page: tapping a book plays it).
enum BookAction {
  bookmarks,
  finish,
  unfinish,
  download,
  showDownloads,
  showPaused,
  showWaiting,
  saveM4b,
  saveMp3,
  saveChapters,
}

/// Whether the library (as last read from the computer) has [docId] marked
/// as finished; null when it doesn't know the book.
bool? _markedFinished(Deps deps, String docId) {
  final cached = decodeLibraryCache(deps.app.desktopStore.cachedLibrary);
  for (final d in cached ?? const <DocSummary>[]) {
    if (d.id == docId) return d.finished;
  }
  return null;
}

/// The menu entries that apply to [c]'s book right now, in menu order.
List<BookAction> bookActionsFor(BuildContext context, PlayerController c) {
  final deps = Deps.maybeOf(context);
  if (deps == null) return const [];
  final id = c.download.docId;
  // The rest is the computer's, and it doesn't know the phone's own books.
  if (LocalBooks.owns(id)) {
    return [if (deps.player?.bookmarks != null) BookAction.bookmarks];
  }
  final dm = deps.downloads;
  final files = {
    for (final d in dm.downloads)
      if (d.docId == id && d.isWhole) d.format,
  };
  final parts = dm.books[id];
  return [
    if (deps.player?.bookmarks != null) BookAction.bookmarks,
    // "Mark as finished" for a book you stop before the end (credits,
    // an index, the next book's preview).
    if (_markedFinished(deps, id) == true)
      BookAction.unfinish
    else
      BookAction.finish,
    // Sent with what the computer had made: the rest can still come.
    if (files.isEmpty && (parts == null || dm.sentAll(id)))
      BookAction.download
    else if (parts != null && !parts.isComplete && !dm.sentAll(id))
      dm.isPaused(id)
          ? BookAction.showPaused
          : parts.status == BookDownloadStatus.offline ||
                parts.status == BookDownloadStatus.storageFull
          ? BookAction.showWaiting
          : BookAction.showDownloads,
    if (!files.contains('m4b')) BookAction.saveM4b,
    if (!files.contains('mp3')) BookAction.saveMp3,
    BookAction.saveChapters,
  ];
}

String bookActionLabel(BookAction a) => switch (a) {
  BookAction.bookmarks => 'Bookmarks',
  BookAction.finish => 'Mark as finished',
  BookAction.unfinish => 'Mark as unfinished',
  BookAction.download => 'Download to this phone',
  BookAction.showDownloads => 'Downloading — see Downloads',
  BookAction.showPaused => 'Download paused — see Downloads',
  BookAction.showWaiting => 'Download on hold — see Downloads',
  BookAction.saveM4b => 'Save as audiobook file (M4B)',
  BookAction.saveMp3 => 'Save as MP3',
  BookAction.saveChapters => 'Save some chapters',
};

/// Needs the computer: everything but bookmarks and the Downloads link.
bool bookActionNeedsComputer(BookAction a) =>
    a == BookAction.finish ||
    a == BookAction.unfinish ||
    a == BookAction.download ||
    a == BookAction.saveM4b ||
    a == BookAction.saveMp3 ||
    a == BookAction.saveChapters;

/// Why [a] can't be done right now, in a few words; null when it can.
String? bookActionBlocked(BuildContext context, BookAction a) {
  if (!bookActionNeedsComputer(a)) return null;
  final app = Deps.maybeOf(context)?.app;
  if (app == null || !app.isConnected) return 'Needs your computer';
  // An older one would make the whole book instead.
  if (a == BookAction.saveChapters && !app.canPickChapters) {
    return 'Update Kotoba on your computer first';
  }
  return null;
}

/// The three ways to save the book as a file: one "Save as audio file…"
/// entry in the menu (they took three of its eight lines), a sheet behind it.
bool isSaveAction(BookAction a) =>
    a == BookAction.saveM4b ||
    a == BookAction.saveMp3 ||
    a == BookAction.saveChapters;

/// The sheet behind "Save as audio file…": [saves], each with why it can't
/// be done now when it can't.
Future<void> showSaveSheet(
  BuildContext context,
  PlayerController c,
  List<BookAction> saves, {
  required ShowPlayer show,
}) async {
  final pick = await showSheet<BookAction>(
    context,
    isScrollControlled: false,
    builder: (ctx) => SingleChildScrollView(
      child: Column(
        key: const Key('save-sheet'),
        mainAxisSize: MainAxisSize.min,
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Padding(
            padding: const EdgeInsets.fromLTRB(Space.s9, 0, Space.s9, Space.s4),
            child: Text(
              'Save as audio file',
              style: Theme.of(ctx).textTheme.titleLarge,
            ),
          ),
          for (final a in saves)
            ListTile(
              key: Key('save-${a.name}'),
              contentPadding: const EdgeInsets.symmetric(horizontal: Space.s9),
              leading: Icon(switch (a) {
                BookAction.saveChapters => Icons.playlist_play_rounded,
                _ => Icons.audio_file_outlined,
              }),
              title: Text(switch (a) {
                BookAction.saveM4b => 'Audiobook file (M4B)',
                BookAction.saveMp3 => 'MP3',
                _ => 'Some chapters',
              }),
              subtitle: switch (bookActionBlocked(context, a)) {
                final why? => Text(why),
                null => null,
              },
              enabled: bookActionBlocked(context, a) == null,
              onTap: () => Navigator.pop(ctx, a),
            ),
          const SizedBox(height: Space.s4),
        ],
      ),
    ),
  );
  if (pick != null && context.mounted) {
    await runBookAction(context, c, pick, show: show);
  }
}

Future<void> runBookAction(
  BuildContext context,
  PlayerController c,
  BookAction a, {
  required ShowPlayer show,
}) async {
  switch (a) {
    case BookAction.bookmarks:
      return showBookmarksSheet(context, c, show: show);
    case BookAction.finish:
    case BookAction.unfinish:
      return _setFinished(context, c, a == BookAction.finish);
    case BookAction.download:
      return _download(context, c);
    case BookAction.showDownloads:
    case BookAction.showPaused:
    case BookAction.showWaiting:
      return _goToDownloads(Navigator.of(context));
    case BookAction.saveM4b:
      return _saveAsFile(context, c, 'm4b');
    case BookAction.saveMp3:
      return _saveAsFile(context, c, 'mp3');
    case BookAction.saveChapters:
      return _saveChapters(context, c);
  }
}

DocSummary _docOf(PlayerController c) => DocSummary(
  id: c.download.docId,
  title: c.download.docTitle,
  filename: '',
  format: '',
  status: 'ready',
  hasCover: false,
);

void _goToDownloads(NavigatorState nav) {
  if (nav.mounted) nav.popUntil((r) => r.isFirst);
  homeTab.value = kDownloadsTab;
}

void _say(BuildContext context, String text) => _sayer(context)(text);

/// Says things with "View" on the player screen ([context]), or on the screen
/// that is open when the player is closed by then.
void Function(String text) _sayer(BuildContext context) {
  // The player screen's own messenger (the snackbar goes with the screen).
  final messenger = ScaffoldMessenger.of(context);
  // The navigator is looked up now: "View" closes the screen.
  final nav = Navigator.of(context);
  return (text) => messengerAfter(messenger)
    ?..hideCurrentSnackBar()
    ..showSnackBar(
      messageSnackBar(
        text,
        actionLabel: 'View',
        onAction: () => _goToDownloads(nav),
      ),
    );
}

/// "Mark as finished" / "Mark as unfinished", on the computer; the Library
/// reads the change back.
Future<void> _setFinished(
  BuildContext context,
  PlayerController c,
  bool finished,
) async {
  final deps = Deps.of(context);
  final api = deps.app.api;
  if (api == null || !deps.app.isConnected) {
    _say(context, 'Connect to your computer first');
    return;
  }
  final messenger = ScaffoldMessenger.of(context);
  Future<bool> set(bool v) async {
    try {
      await api.setFinished(c.download.docId, v);
      deps.app.bumpLibrary();
      return true;
    } catch (e) {
      deps.app.noteTransportError(e);
      messengerAfter(messenger)
        ?..hideCurrentSnackBar()
        ..showSnackBar(messageSnackBar("Couldn't reach your computer"));
      return false;
    }
  }

  if (!await set(finished)) return;
  messengerAfter(messenger)
    ?..hideCurrentSnackBar()
    ..showSnackBar(
      messageSnackBar(
        finished ? 'Marked as finished' : 'Marked as unfinished',
        actionLabel: 'Undo',
        onAction: () => set(!finished),
      ),
    );
}

/// "Download to this phone": saves the book part by part as the computer
/// makes it (the same as the Library's multi-select Download).
Future<void> _download(BuildContext context, PlayerController c) async {
  final say = _sayer(context);
  await Deps.of(context).downloads.startBook(_docOf(c));
  say('Downloading to this phone');
}

/// "Save as audiobook file / MP3": takes a finished file of that format from
/// the computer when there is one that still matches the book, otherwise asks it to prepare one. With
/// [chapters] the same for a file of only those.
Future<void> _saveAsFile(
  BuildContext context,
  PlayerController c,
  String fmt, {
  List<ExportChapter>? chapters,
}) async {
  final deps = Deps.of(context);
  final api = deps.app.api;
  if (api == null || !deps.app.isConnected) {
    _say(context, 'Connect to your computer first');
    return;
  }
  final say = _sayer(context);
  final doc = _docOf(c);
  final ids = chapters?.map((x) => x.id).toList();
  try {
    final exports = [...await api.listExports(doc.id, partial: ids != null)]
      ..sort((a, b) => (b.createdAt ?? '').compareTo(a.createdAt ?? ''));
    for (final e in exports) {
      if ((e.format ?? '') != fmt) continue;
      if (!_sameChapters(e.chapterIds, ids)) continue;
      if (e.outdated) continue;
      if (deps.downloads.forExport(e.jobId) != null) {
        say('Already on this phone');
        return;
      }
      if (e.isDone && !e.removedFromComputer) {
        unawaited(deps.downloads.start(doc, e));
        say('Downloading the ${formatShort(fmt)} file');
        return;
      }
      if (e.isActive) {
        say('Already being prepared');
        return;
      }
    }
    final id = await api.startExport(doc.id, fmt, chapterIds: ids);
    deps.tracker.add(
      TrackedExport(
        jobId: id,
        docId: doc.id,
        title: doc.title,
        format: fmt,
        startedAt: DateTime.now(),
        chapterIds: ids,
        chapters: chapters == null
            ? null
            : chaptersLabel([for (final x in chapters) x.position]),
      ),
    );
    say(
      ids == null
          ? 'Preparing your audiobook — follow it in Downloads'
          : 'Preparing your chapters — follow it in Downloads',
    );
  } catch (e) {
    deps.app.noteTransportError(e);
    say('Could not start preparing the audiobook');
  }
}

bool _sameChapters(List<String>? a, List<String>? b) => a == null || b == null
    ? a == b
    : a.length == b.length && a.toSet().containsAll(b);

/// "Save some chapters": one file of the chapters chosen in a sheet.
Future<void> _saveChapters(BuildContext context, PlayerController c) async {
  final api = Deps.of(context).app.api;
  if (api == null) return _say(context, 'Connect to your computer first');
  final pick = await showChaptersSheet(
    context,
    api: api,
    docId: c.download.docId,
    currentChunkId: c.map?.locate(c.positionMs)?.segment.chunkId,
  );
  if (pick == null || !context.mounted) return;
  await _saveAsFile(context, c, pick.format, chapters: pick.chapters);
}

/// The book's bookmarks and notes; tapping one plays from there.
Future<void> showBookmarksSheet(
  BuildContext context,
  PlayerController c, {
  required ShowPlayer show,
}) {
  return showSheet<void>(
    context,
    maxHeightFactor: 0.7,
    builder: (ctx) => ListView(
      shrinkWrap: true,
      padding: const EdgeInsets.fromLTRB(Space.s7, 0, Space.s7, Space.s7),
      children: [
        BookmarksSection(
          doc: _docOf(c),
          emptyText: 'No bookmarks yet. Tap Bookmark while listening.',
          onJump: (b) async {
            Navigator.of(ctx).pop();
            if (!c.reaches(b.sentenceId)) {
              return jumpToBookmark(context, b, show: show);
            }
            final ms = c.map?.msForSentenceOrNext(b.sentenceId, b.offsetS);
            if (ms != null) await c.seekTo(ms);
            unawaited(c.play());
          },
        ),
      ],
    ),
  );
}
