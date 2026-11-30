import 'package:flutter/material.dart';

import '../protocol/bookmark.dart';
import '../state/bookmark_repository.dart';

/// A bottom sheet to write, change or delete a bookmark's note. Saves on
/// "Save"; "Delete" removes the bookmark. Reads and writes the local copy, so
/// it works offline (the repository syncs later).
Future<void> showBookmarkNoteSheet(
  BuildContext context,
  BookmarkRepository repo,
  PhoneBookmark bookmark,
) {
  return showModalBottomSheet<void>(
    context: context,
    isScrollControlled: true,
    showDragHandle: true,
    builder: (ctx) => _NoteSheet(repo: repo, bookmark: bookmark),
  );
}

class _NoteSheet extends StatefulWidget {
  const _NoteSheet({required this.repo, required this.bookmark});
  final BookmarkRepository repo;
  final PhoneBookmark bookmark;
  @override
  State<_NoteSheet> createState() => _NoteSheetState();
}

class _NoteSheetState extends State<_NoteSheet> {
  late final TextEditingController _note = TextEditingController(
    text: widget.bookmark.note ?? '',
  );

  @override
  void dispose() {
    _note.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final b = widget.bookmark;
    return Padding(
      padding: EdgeInsets.fromLTRB(
        16,
        0,
        16,
        16 + MediaQuery.viewInsetsOf(context).bottom,
      ),
      child: Column(
        mainAxisSize: MainAxisSize.min,
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          if (b.quote.isNotEmpty)
            Padding(
              padding: const EdgeInsets.only(bottom: 12),
              child: Text(
                b.quote,
                key: const Key('note-quote'),
                maxLines: 4,
                overflow: TextOverflow.ellipsis,
                style: theme.textTheme.bodyMedium?.copyWith(
                  color: theme.colorScheme.onSurfaceVariant,
                  fontStyle: FontStyle.italic,
                ),
              ),
            ),
          TextField(
            key: const Key('note-field'),
            controller: _note,
            autofocus: true,
            minLines: 3,
            maxLines: 6,
            textCapitalization: TextCapitalization.sentences,
            decoration: const InputDecoration(
              hintText: 'Add a note',
              border: OutlineInputBorder(),
            ),
          ),
          const SizedBox(height: 12),
          Row(
            children: [
              TextButton(
                key: const Key('note-delete'),
                style: TextButton.styleFrom(
                  foregroundColor: theme.colorScheme.error,
                ),
                onPressed: () {
                  widget.repo.remove(b.id);
                  // The sheet's own context is gone once it closes.
                  showBookmarkDeleted(context, widget.repo, b);
                  Navigator.pop(context);
                },
                child: const Text('Delete bookmark'),
              ),
              const Spacer(),
              FilledButton(
                key: const Key('note-save'),
                onPressed: () {
                  widget.repo.setNote(b.id, _note.text);
                  Navigator.pop(context);
                },
                child: const Text('Save'),
              ),
            ],
          ),
        ],
      ),
    );
  }
}

/// "Bookmark deleted" with Undo, which brings [b] back as it was.
void showBookmarkDeleted(
  BuildContext context,
  BookmarkRepository repo,
  PhoneBookmark b,
) {
  ScaffoldMessenger.of(context)
    ..hideCurrentSnackBar()
    ..showSnackBar(
      SnackBar(
        content: const Text('Bookmark deleted'),
        action: SnackBarAction(
          key: const Key('bookmark-undo'),
          label: 'Undo',
          onPressed: () => repo.restore(b),
        ),
      ),
    );
}
