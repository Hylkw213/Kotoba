import 'package:flutter/material.dart';

import '../app.dart';
import '../widgets/bookmark_note_sheet.dart';
import 'player_action.dart';
import 'player_controller.dart';
import '../ui/ui.dart';

/// The player screen's "Bookmark" action: saves a bookmark at the sentence being
/// played right away (offline too), then offers to add a note. Absent when the
/// app has no bookmark store (tests).
class BookmarkButton extends StatelessWidget {
  const BookmarkButton({super.key, required this.controller});
  final PlayerController controller;

  @override
  Widget build(BuildContext context) {
    final repo = Deps.maybeOf(context)?.player?.bookmarks;
    if (repo == null) return const SizedBox.shrink();
    return PlayerAction(
      key: const Key('bookmark'),
      icon: const Icon(Icons.bookmark_add_outlined),
      label: 'Bookmark',
      semanticsLabel: 'Add a bookmark here',
      onPressed: () {
        final messenger = ScaffoldMessenger.of(context);
        messenger.hideCurrentSnackBar();
        final anchor = controller.bookmarkAnchor();
        if (anchor == null) {
          messenger.showSnackBar(
            messageSnackBar('Nothing to bookmark yet', topOf: context),
          );
          return;
        }
        final b = repo.add(
          controller.download.docId,
          anchor,
          chapterTitle: controller.chapterTitle,
        );
        messenger.showSnackBar(
          messageSnackBar(
            'Bookmark saved',
            actionLabel: 'Add note',
            onAction: () => showBookmarkNoteSheet(context, repo, b),
            topOf: context,
          ),
        );
      },
    );
  }
}
