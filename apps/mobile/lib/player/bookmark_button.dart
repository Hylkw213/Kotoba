import 'package:flutter/material.dart';

import '../app.dart';
import '../widgets/bookmark_note_sheet.dart';
import '../widgets/top_snack_bar.dart';
import 'player_controller.dart';

/// The player screen's "Bookmark" chip: saves a bookmark at the sentence being
/// played right away (offline too), then offers to add a note. Absent when the
/// app has no bookmark store (tests).
class BookmarkChip extends StatelessWidget {
  const BookmarkChip({super.key, required this.controller});
  final PlayerController controller;

  @override
  Widget build(BuildContext context) {
    final repo = Deps.maybeOf(context)?.player?.bookmarks;
    if (repo == null) return const SizedBox.shrink();
    return ActionChip(
      key: const Key('bookmark'),
      avatar: const Icon(Icons.bookmark_add_outlined, size: 18),
      label: const Text('Bookmark'),
      onPressed: () {
        final messenger = ScaffoldMessenger.of(context);
        messenger.hideCurrentSnackBar();
        final anchor = controller.bookmarkAnchor();
        if (anchor == null) {
          messenger.showSnackBar(
            playerSnackBar(context, 'Nothing to bookmark yet'),
          );
          return;
        }
        final b = repo.add(
          controller.download.docId,
          anchor,
          chapterTitle: controller.chapterTitle,
        );
        messenger.showSnackBar(
          playerSnackBar(
            context,
            'Bookmark saved',
            action: SnackBarAction(
              label: 'Add note',
              onPressed: () => showBookmarkNoteSheet(context, repo, b),
            ),
          ),
        );
      },
    );
  }
}
