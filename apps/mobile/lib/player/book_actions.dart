import 'dart:async';

import 'package:flutter/material.dart';

import '../app.dart';
import '../logic/labels.dart';
import '../logic/library_cache.dart';
import '../protocol/models.dart';
import '../screens/bookmarks_section.dart';
import '../screens/home_shell.dart' show homeTab, kDownloadsTab;
import '../state/export_tracker.dart';
import 'player_controller.dart';

/// What the player's overflow menu can do for the book it is playing (there
/// is no separate book page: tapping a book plays it).
enum BookAction {
  bookmarks,
  finish,
  unfinish,
  download,
  showDownloads,
  saveM4b,
  saveMp3,
}

/// Whether the library (as last read from the computer) has [docId] marked
/// as finished; null when it doesn't know the book.
bool? _markedFinished(Deps deps, String docId) {
  final cached = decodeLibraryCache(deps.app.desktopStore.cachedLibrary);
  for (final d in cached?.docs ?? const <DocSummary>[]) {
    if (d.id == docId) return d.finished;
  }
  return null;
}

/// The menu entries that apply to [c]'s book right now, in menu order.
List<BookAction> bookActionsFor(BuildContext context, PlayerController c) {
  final deps = Deps.maybeOf(context);
  if (deps == null) return const [];
  final id = c.download.docId;
  final dm = deps.downloads;
  final files = {
    for (final d in dm.downloads)
      if (d.docId == id) d.format,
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
    if (parts == null && files.isEmpty)
      BookAction.download
    else if (parts != null && !parts.isComplete)
      BookAction.showDownloads,
    if (!files.contains('m4b')) BookAction.saveM4b,
    if (!files.contains('mp3')) BookAction.saveMp3,
  ];
}

String bookActionLabel(BookAction a) => switch (a) {
  BookAction.bookmarks => 'Bookmarks',
  BookAction.finish => 'Mark as finished',
  BookAction.unfinish => 'Mark as unfinished',
  BookAction.download => 'Download to this phone',
  BookAction.showDownloads => 'Downloading — see Downloads',
  BookAction.saveM4b => 'Save as audiobook file (M4B)',
  BookAction.saveMp3 => 'Save as MP3',
};

/// Needs the computer: everything but bookmarks and the Downloads link.
bool bookActionNeedsComputer(BookAction a) =>
    a == BookAction.finish ||
    a == BookAction.unfinish ||
    a == BookAction.download ||
    a == BookAction.saveM4b ||
    a == BookAction.saveMp3;

Future<void> runBookAction(
  BuildContext context,
  PlayerController c,
  BookAction a,
) async {
  switch (a) {
    case BookAction.bookmarks:
      return showBookmarksSheet(context, c);
    case BookAction.finish:
    case BookAction.unfinish:
      return _setFinished(context, c, a == BookAction.finish);
    case BookAction.download:
      return _download(context, c);
    case BookAction.showDownloads:
      return _goToDownloads(Navigator.of(context));
    case BookAction.saveM4b:
      return _saveAsFile(context, c, 'm4b');
    case BookAction.saveMp3:
      return _saveAsFile(context, c, 'mp3');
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

void _say(BuildContext context, String text, {bool withView = false}) {
  final messenger = ScaffoldMessenger.of(context);
  // The player screen's own messenger (the snackbar goes with the screen).
  // The navigator is looked up now: "View" closes the screen.
  final nav = Navigator.of(context);
  messenger
    ..hideCurrentSnackBar()
    ..showSnackBar(
      SnackBar(
        content: Text(text),
        persist: false,
        action: withView
            ? SnackBarAction(
                label: 'View',
                onPressed: () => _goToDownloads(nav),
              )
            : null,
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
      messenger
        ..hideCurrentSnackBar()
        ..showSnackBar(
          const SnackBar(
            content: Text("Couldn't reach your computer"),
            persist: false,
          ),
        );
      return false;
    }
  }

  if (!await set(finished)) return;
  messenger
    ..hideCurrentSnackBar()
    ..showSnackBar(
      SnackBar(
        content: Text(finished ? 'Marked as finished' : 'Marked as unfinished'),
        persist: false,
        action: SnackBarAction(label: 'Undo', onPressed: () => set(!finished)),
      ),
    );
}

/// "Download to this phone": saves the book part by part as the computer
/// makes it (the same as the Library's multi-select Download).
Future<void> _download(BuildContext context, PlayerController c) async {
  await Deps.of(context).downloads.startBook(_docOf(c));
  if (!context.mounted) return;
  _say(context, 'Downloading to this phone', withView: true);
}

/// "Save as audiobook file / MP3": takes a finished file of that format from
/// the computer when there is one, otherwise asks it to prepare one.
Future<void> _saveAsFile(
  BuildContext context,
  PlayerController c,
  String fmt,
) async {
  final deps = Deps.of(context);
  final api = deps.app.api;
  if (api == null || !deps.app.isConnected) {
    _say(context, 'Connect to your computer first');
    return;
  }
  final doc = _docOf(c);
  try {
    final exports = [...await api.listExports(doc.id)]
      ..sort((a, b) => (b.createdAt ?? '').compareTo(a.createdAt ?? ''));
    for (final e in exports) {
      if ((e.format ?? '') != fmt) continue;
      if (e.isDone && !e.removedFromComputer) {
        unawaited(deps.downloads.start(doc, e));
        if (context.mounted) {
          _say(
            context,
            'Downloading the ${formatShort(fmt)} file',
            withView: true,
          );
        }
        return;
      }
      if (e.isActive) {
        if (context.mounted) {
          _say(context, 'Already being prepared', withView: true);
        }
        return;
      }
    }
    final id = await api.startExport(doc.id, fmt);
    deps.tracker.add(
      TrackedExport(
        jobId: id,
        docId: doc.id,
        title: doc.title,
        format: fmt,
        startedAt: DateTime.now(),
      ),
    );
    if (context.mounted) {
      _say(
        context,
        'Preparing your audiobook — follow it in Downloads',
        withView: true,
      );
    }
  } catch (e) {
    deps.app.noteTransportError(e);
    if (context.mounted) {
      _say(context, 'Could not start preparing the audiobook');
    }
  }
}

/// The book's bookmarks and notes; tapping one plays from there.
Future<void> showBookmarksSheet(BuildContext context, PlayerController c) {
  return showModalBottomSheet<void>(
    context: context,
    showDragHandle: true,
    isScrollControlled: true,
    builder: (ctx) => SafeArea(
      child: ConstrainedBox(
        constraints: BoxConstraints(
          maxHeight: MediaQuery.sizeOf(ctx).height * 0.7,
        ),
        child: ListView(
          shrinkWrap: true,
          padding: const EdgeInsets.fromLTRB(16, 0, 16, 16),
          children: [
            BookmarksSection(
              doc: _docOf(c),
              emptyText: 'No bookmarks yet. Tap Bookmark while listening.',
              onJump: (b) async {
                Navigator.of(ctx).pop();
                final ms = c.map?.msForSentenceOrNext(b.sentenceId, b.offsetS);
                if (ms != null) await c.seekTo(ms);
                unawaited(c.play());
              },
            ),
          ],
        ),
      ),
    ),
  );
}
