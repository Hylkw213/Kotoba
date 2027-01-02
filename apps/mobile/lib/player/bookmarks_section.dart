import 'dart:async';

import 'package:flutter/material.dart';

import '../app_message.dart';
import '../deps.dart';
import 'player_controller.dart';
import '../protocol/bookmark.dart';
import '../protocol/models.dart';
import '../state/bookmark_repository.dart';
import '../widgets/bookmark_note_sheet.dart';
import '../ui/ui.dart';
import '../theme/tokens.dart';

/// Shows the player's page (`showPlayer`, handed over by the page).
typedef ShowPlayer =
    Future<void> Function(BuildContext context, PlayerController c);

/// A book's bookmarks and notes (the player's Bookmarks sheet): tap one to
/// play from there. Reads the phone's own copy, so it shows (and edits)
/// offline too.
class BookmarksSection extends StatelessWidget {
  const BookmarksSection({
    super.key,
    required this.doc,
    required this.onJump,
    this.emptyText,
  });
  final DocSummary doc;

  /// What a tap on a bookmark does.
  final Future<void> Function(PhoneBookmark b) onJump;

  /// Shown when there are none; null shows nothing at all.
  final String? emptyText;

  @override
  Widget build(BuildContext context) {
    final repo = Deps.of(context).player?.bookmarks;
    if (repo == null) return const SizedBox.shrink();
    return ListenableBuilder(
      listenable: repo,
      builder: (context, _) {
        final items = repo.forDoc(doc.id);
        final theme = Theme.of(context);
        if (items.isEmpty) {
          final e = emptyText;
          if (e == null) return const SizedBox.shrink();
          return Column(
            key: const Key('bookmarks-section'),
            crossAxisAlignment: CrossAxisAlignment.stretch,
            children: [
              Text('Bookmarks', style: theme.textTheme.titleMedium),
              const SizedBox(height: Space.s6),
              Text(
                e,
                style: theme.textTheme.bodyMedium?.copyWith(
                  color: theme.colorScheme.onSurfaceVariant,
                ),
              ),
            ],
          );
        }
        return Column(
          key: const Key('bookmarks-section'),
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            Text('Bookmarks', style: theme.textTheme.titleMedium),
            for (final b in items)
              _BookmarkTile(
                bookmark: b,
                onTap: () => onJump(b),
                onEdit: () => showBookmarkNoteSheet(context, repo, b),
                onDelete: () => _delete(context, repo, b),
              ),
          ],
        );
      },
    );
  }

  void _delete(BuildContext context, BookmarkRepository repo, PhoneBookmark b) {
    repo.remove(b.id);
    showBookmarkDeleted(context, repo, b);
  }
}

class _BookmarkTile extends StatelessWidget {
  const _BookmarkTile({
    required this.bookmark,
    required this.onTap,
    required this.onEdit,
    required this.onDelete,
  });
  final PhoneBookmark bookmark;
  final VoidCallback onTap, onEdit, onDelete;

  @override
  Widget build(BuildContext context) {
    final b = bookmark;
    final theme = Theme.of(context);
    final sub = [
      if (b.lost) "Can't find this passage",
      if (!b.lost && (b.chapterTitle ?? '').isNotEmpty)
        ownDirection(b.chapterTitle!),
    ].join(' · ');
    return ListTile(
      key: Key('bookmark-${b.id}'),
      contentPadding: EdgeInsets.zero,
      leading: const Icon(Icons.bookmark_rounded),
      title: Text(
        b.quote.isEmpty ? 'Bookmark' : ownDirection(b.quote),
        maxLines: 3,
        overflow: TextOverflow.ellipsis,
      ),
      subtitle: (b.hasNote || sub.isNotEmpty)
          ? Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                if (b.hasNote)
                  Text(
                    ownDirection(b.note!),
                    maxLines: 3,
                    overflow: TextOverflow.ellipsis,
                    style: theme.textTheme.bodyMedium,
                  ),
                if (sub.isNotEmpty) Text(sub),
              ],
            )
          : null,
      onTap: b.lost ? null : onTap,
      trailing: PopupMenuButton<String>(
        key: Key('bookmark-menu-${b.id}'),
        onSelected: (v) => v == 'edit' ? onEdit() : onDelete(),
        itemBuilder: (_) => const [
          PopupMenuItem(value: 'edit', child: Text('Edit note')),
          PopupMenuItem(value: 'delete', child: Text('Delete')),
        ],
      ),
    );
  }
}

/// Only a file with other chapters is on the phone, and no computer in reach.
const bookmarkNotInFileText =
    'That chapter is not on this phone. Connect to your computer to listen';

/// Plays [b]'s book from the bookmark: opens it (a saved copy first, else
/// streaming), seeks to the sentence and starts, then shows the player
/// ([show]).
Future<void> jumpToBookmark(
  BuildContext context,
  PhoneBookmark b, {
  required ShowPlayer show,
}) async {
  final host = Deps.of(context).player;
  if (host == null) return;
  final messenger = ScaffoldMessenger.of(context);
  var c = host.current;
  if (c == null || c.download.docId != b.docId || !c.reaches(b.sentenceId)) {
    c = await host.openDoc(b.docId, showing: true);
  }
  if (c != null && !c.reaches(b.sentenceId)) {
    messengerAfter(
      messenger,
    )?.showSnackBar(messageSnackBar(bookmarkNotInFileText));
    return;
  }
  if (c == null || c.error != null) {
    messengerAfter(
      messenger,
    )?.showSnackBar(messageSnackBar('Could not open this book'));
    return;
  }
  final ms = c.map?.msForSentenceOrNext(b.sentenceId, b.offsetS);
  if (ms != null) await c.seekTo(ms);
  unawaited(c.play());
  if (!context.mounted) return;
  await show(context, c);
}
