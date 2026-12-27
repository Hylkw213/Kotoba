// The Library's per-book menu (the desktop card's ⋯ menu) and the sheets it
// opens: Edit details, Add to collection, Manage collections.
import 'package:flutter/material.dart';

import '../logic/history.dart' show progressText;
import '../logic/library_view.dart' show seriesLabel;
import '../protocol/kotoba_api.dart';
import '../protocol/models.dart';
import '../widgets/cover.dart';
import '../ui/ui.dart';

enum BookMenuAction {
  finish,
  unfinish,
  prepare,
  prepareNext,
  dequeue,
  unprepare,
  download,
  learn,
  translation,
  unlearn,
  collections,
  edit,
  reextract,
  delete,
}

/// What the book menu offers for [doc] right now, in menu order. The same
/// rules as the desktop card: Prepare while the book isn't prepared or
/// queued, Prepare next and Remove from queue while it waits, Remove from
/// queue while it is being made, Remove from Prepared once it is done.
List<BookMenuAction> bookMenuActions(
  DocSummary doc, {
  DesktopQueueItem? queued,
  bool prepared = false,
  bool onPhone = false,
  bool? audioOnPhone,
}) {
  final ready = doc.isReady;
  // In the Library with only its text (or some audio): the computer has
  // made (some of) it since, so there is audio to send (#344).
  final more =
      onPhone && !(audioOnPhone ?? onPhone) && (prepared || queued != null);
  return [
    // The toggle follows the mark itself, as on the desktop: a book read to
    // the end without one still offers "Mark as finished".
    if (ready) doc.finished ? BookMenuAction.unfinish : BookMenuAction.finish,
    // The text and whatever audio is made; the phone voice reads the rest.
    if (ready && (!onPhone || more)) BookMenuAction.download,
    if (ready && queued == null && !prepared) BookMenuAction.prepare,
    if (ready && queued != null && !queued.isGenerating)
      BookMenuAction.prepareNext,
    if (ready && queued != null) BookMenuAction.dequeue,
    if (ready && queued == null && prepared) BookMenuAction.unprepare,
    if (doc.learning) ...[
      BookMenuAction.translation,
      BookMenuAction.unlearn,
    ] else if (ready)
      BookMenuAction.learn,
    BookMenuAction.collections,
    BookMenuAction.edit,
    if (doc.status != 'extracting') BookMenuAction.reextract,
    BookMenuAction.delete,
  ];
}

String bookMenuLabel(BookMenuAction a) => switch (a) {
  BookMenuAction.finish => 'Mark as finished',
  BookMenuAction.unfinish => 'Mark as unfinished',
  BookMenuAction.prepare => 'Prepare and send',
  BookMenuAction.prepareNext => 'Prepare next',
  BookMenuAction.dequeue => 'Remove from queue',
  BookMenuAction.unprepare => 'Remove from Prepared',
  BookMenuAction.download => 'Send to phone',
  BookMenuAction.learn => 'Add to Language learning…',
  BookMenuAction.translation => 'Translation…',
  BookMenuAction.unlearn => 'Remove from Language learning',
  BookMenuAction.collections => 'Add to collection…',
  BookMenuAction.edit => 'Edit details',
  BookMenuAction.reextract => 'Re-extract text',
  BookMenuAction.delete => 'Delete',
};

IconData _icon(BookMenuAction a) => switch (a) {
  BookMenuAction.finish => Icons.check_circle_outline_rounded,
  BookMenuAction.unfinish => Icons.undo_rounded,
  BookMenuAction.prepare => Icons.record_voice_over_outlined,
  BookMenuAction.prepareNext => Icons.vertical_align_top_rounded,
  BookMenuAction.dequeue => Icons.remove_circle_outline_rounded,
  BookMenuAction.unprepare => Icons.remove_circle_outline_rounded,
  BookMenuAction.download => Icons.send_to_mobile_outlined,
  BookMenuAction.learn => Icons.school_outlined,
  BookMenuAction.translation => Icons.translate_rounded,
  BookMenuAction.unlearn => Icons.remove_circle_outline_rounded,
  BookMenuAction.collections => Icons.playlist_add_rounded,
  BookMenuAction.edit => Icons.edit_outlined,
  BookMenuAction.reextract => Icons.refresh_rounded,
  BookMenuAction.delete => Icons.delete_outline_rounded,
};

String? _hint(BookMenuAction a) => switch (a) {
  BookMenuAction.dequeue => 'The audio made so far is kept',
  BookMenuAction.unprepare => 'Clears the mark; the audio is kept',
  BookMenuAction.prepare =>
    'Choose a voice; it comes to this phone when it is ready',
  BookMenuAction.download =>
    'The text and the audio made so far; the phone voice reads the rest',
  BookMenuAction.prepareNext => 'Moves it to the front of the queue',
  BookMenuAction.learn => 'With a translation, and what each word means',
  BookMenuAction.unlearn => 'Its translation and your words are kept',
  BookMenuAction.reextract => "Reads the book's file again, for new chapters",
  _ => null,
};

/// The book menu header's state line: "55% read · #2 in your computer's
/// queue · On this phone".
String bookMenuState(
  DocSummary doc, {
  DesktopQueueItem? queued,
  bool prepared = false,
  bool onPhone = false,
  bool? audioOnPhone,
}) {
  if (!doc.isReady) {
    return doc.status == 'error' || doc.status == 'failed'
        ? 'Could not be prepared on your computer'
        : 'Being read in on your computer';
  }
  final q = queued;
  return [
    doc.finished ? 'Finished' : progressText(doc),
    if (q != null)
      q.isFailed
          ? "Couldn't finish preparing"
          : q.isGenerating
          ? 'Preparing on your computer'
          : "#${q.position + 1} in your computer's queue"
    else if (prepared)
      'Prepared',
    if (onPhone)
      (audioOnPhone ?? true) ? 'On this phone' : 'Its text on this phone',
  ].join(' · ');
}

/// What the Library's menu offers for a book on this phone (#344).
enum PhoneBookAction {
  finish('Mark as finished', Icons.check_circle_outline_rounded),
  unfinish('Mark as unfinished', Icons.undo_rounded),
  getRest('Get the rest of the audio', Icons.record_voice_over_outlined),
  pause('Pause download', Icons.pause_rounded),
  resume('Resume download', Icons.download_outlined),
  learn('Add to Language learning…', Icons.school_outlined),
  translation('Translation…', Icons.translate_rounded),
  unlearn('Remove from Language learning', Icons.remove_circle_outline_rounded),
  stopFile('Stop making the file', Icons.stop_circle_outlined),
  retryFile('Try again', Icons.refresh_rounded),
  dismissFile('Forget the failed file', Icons.close_rounded),
  translateHere('Translate on this phone…', Icons.translate_rounded),
  send('Send to computer', Icons.upload_file_rounded),
  remove('Remove from this phone', Icons.delete_outline_rounded);

  const PhoneBookAction(this.label, this.icon);
  final String label;
  final IconData icon;
}

/// The menu of a book in the Library: its title, where it stands
/// ([state]), then [actions]. Returns the chosen one.
Future<PhoneBookAction?> showPhoneBookMenu(
  BuildContext context,
  DocSummary doc, {
  required String state,
  required List<PhoneBookAction> actions,
}) => showSheet<PhoneBookAction>(
  context,
  safeArea: false,
  builder: (ctx) {
    final theme = Theme.of(ctx);
    final muted = theme.textTheme.bodyMedium?.copyWith(
      color: theme.colorScheme.onSurfaceVariant,
    );
    return SafeArea(
      child: SingleChildScrollView(
        key: const Key('phone-book-menu'),
        child: Column(
          mainAxisSize: MainAxisSize.min,
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            Padding(
              padding: const EdgeInsets.fromLTRB(24, 0, 24, 12),
              child: Row(
                children: [
                  CoverImage(doc, width: 44, height: 66),
                  const SizedBox(width: 16),
                  Expanded(
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        Text(
                          doc.title,
                          maxLines: 2,
                          overflow: TextOverflow.ellipsis,
                          style: theme.textTheme.titleMedium,
                        ),
                        if (doc.author case final a?)
                          Text(
                            a,
                            maxLines: 1,
                            overflow: TextOverflow.ellipsis,
                            style: muted,
                          ),
                        const SizedBox(height: 4),
                        Text(
                          state,
                          key: const Key('phone-book-state'),
                          style: muted,
                        ),
                      ],
                    ),
                  ),
                ],
              ),
            ),
            const Divider(height: 1),
            for (final a in actions)
              ListTile(
                key: Key('phone-book-${a.name}'),
                contentPadding: const EdgeInsets.symmetric(horizontal: 24),
                leading: Icon(a.icon),
                title: Text(a.label),
                onTap: () => Navigator.pop(ctx, a),
              ),
          ],
        ),
      ),
    );
  },
);

enum AddBookAction { send, learn }

/// The add button: a book to listen to, which goes on this phone or
/// ([toComputer]) to the computer, or one to learn a language with, for
/// which the computer has to be in reach ([connected]).
Future<AddBookAction?> showAddBookMenu(
  BuildContext context, {
  required bool connected,
  bool toComputer = false,
}) => showSheet<AddBookAction>(
  context,
  builder: (ctx) => Column(
    key: const Key('add-book-menu'),
    mainAxisSize: MainAxisSize.min,
    children: [
      ListTile(
        key: const Key('add-send'),
        contentPadding: const EdgeInsets.symmetric(horizontal: 24),
        leading: Icon(
          toComputer ? Icons.upload_file_rounded : Icons.menu_book_outlined,
        ),
        title: Text(toComputer ? 'Send a book' : 'Add a book'),
        subtitle: const Text('To listen to and read'),
        onTap: () => Navigator.pop(ctx, AddBookAction.send),
      ),
      ListTile(
        key: const Key('add-learn'),
        enabled: connected,
        contentPadding: const EdgeInsets.symmetric(horizontal: 24),
        leading: const Icon(Icons.school_outlined),
        title: const Text('Add a language book'),
        subtitle: Text(
          connected
              ? 'In a language you are learning, with its translation'
              : 'Needs your computer in reach',
        ),
        onTap: () => Navigator.pop(ctx, AddBookAction.learn),
      ),
      const SizedBox(height: 8),
    ],
  ),
);

enum UploadAction { retry, readHere, cancel }

/// The menu of a file on its way to the computer: [detail] says where it
/// stands, then whichever of [actions] apply.
Future<UploadAction?> showUploadMenu(
  BuildContext context,
  DocSummary doc, {
  required String detail,
  required List<UploadAction> actions,
}) => showSheet<UploadAction>(
  context,
  safeArea: false,
  builder: (ctx) {
    final theme = Theme.of(ctx);
    final muted = theme.textTheme.bodyMedium?.copyWith(
      color: theme.colorScheme.onSurfaceVariant,
    );
    return SafeArea(
      child: SingleChildScrollView(
        key: const Key('upload-menu'),
        child: Column(
          mainAxisSize: MainAxisSize.min,
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            Padding(
              padding: const EdgeInsets.fromLTRB(24, 0, 24, 12),
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Text(
                    doc.filename,
                    maxLines: 2,
                    overflow: TextOverflow.ellipsis,
                    style: theme.textTheme.titleMedium,
                  ),
                  const SizedBox(height: 4),
                  Text(detail, key: const Key('upload-detail'), style: muted),
                ],
              ),
            ),
            if (actions.isNotEmpty) const Divider(height: 1),
            for (final a in actions)
              ListTile(
                key: Key('upload-${a.name}'),
                contentPadding: const EdgeInsets.symmetric(horizontal: 24),
                leading: Icon(switch (a) {
                  UploadAction.retry => Icons.refresh_rounded,
                  UploadAction.readHere => Icons.menu_book_rounded,
                  UploadAction.cancel => Icons.close_rounded,
                }),
                title: Text(switch (a) {
                  UploadAction.retry => 'Try sending again',
                  UploadAction.readHere => 'Read on this phone',
                  UploadAction.cancel => "Don't send",
                }),
                onTap: () => Navigator.pop(ctx, a),
              ),
          ],
        ),
      ),
    );
  },
);

/// Asks before taking [doc] off this phone. A book of the computer's
/// ([onComputer]) stays there, and can be sent again.
Future<bool> confirmRemoveFromPhone(
  BuildContext context,
  DocSummary doc, {
  bool onComputer = false,
}) async {
  final ok = await showConfirmDialog(
    context,
    key: const Key('confirm-remove-local'),
    title: 'Remove “${doc.title}”?',
    message: onComputer
        // The text stays: the phone keeps the text of every book of the
        // computer's for its own voice (TextLibrary), until the computer
        // drops the book.
        ? 'Its audio and files are removed from this phone, and it leaves '
              'your Library. The book stays on your computer, and you can '
              'send it here again.'
        : 'The book, your place in it and its bookmarks are removed from '
              "this phone. This can't be undone.",
    confirmLabel: 'Remove',
    confirmKey: const Key('confirm-remove'),
    destructive: true,
  );
  return ok == true;
}

Future<BookMenuAction?> showBookMenu(
  BuildContext context,
  DocSummary doc, {
  required bool connected,
  DesktopQueueItem? queued,
  bool prepared = false,
  bool onPhone = false,
  bool? audioOnPhone,
}) {
  final actions = bookMenuActions(
    doc,
    queued: queued,
    prepared: prepared,
    onPhone: onPhone,
    audioOnPhone: audioOnPhone,
  );
  return showSheet<BookMenuAction>(
    context,
    safeArea: false,
    builder: (ctx) {
      final theme = Theme.of(ctx);
      final cs = theme.colorScheme;
      final sub = [
        if ((doc.author ?? '').trim().isNotEmpty) doc.author!.trim(),
        ?seriesLabel(doc),
      ].join(' · ');
      // Where the book stands, so the entries below make sense ("Remove
      // from Prepared" only reads right next to "Prepared").
      final state = bookMenuState(
        doc,
        queued: queued,
        prepared: prepared,
        onPhone: onPhone,
        audioOnPhone: audioOnPhone,
      );
      return SafeArea(
        child: ConstrainedBox(
          constraints: BoxConstraints(
            maxHeight: MediaQuery.sizeOf(ctx).height * 0.85,
          ),
          child: ListView(
            key: const Key('book-menu'),
            shrinkWrap: true,
            padding: const EdgeInsets.only(bottom: 8),
            children: [
              Padding(
                padding: const EdgeInsets.fromLTRB(24, 0, 24, 12),
                child: Row(
                  children: [
                    CoverImage(doc, width: 44, height: 66),
                    const SizedBox(width: 16),
                    Expanded(
                      child: Column(
                        crossAxisAlignment: CrossAxisAlignment.start,
                        children: [
                          Text(
                            doc.title,
                            maxLines: 2,
                            overflow: TextOverflow.ellipsis,
                            style: theme.textTheme.titleMedium,
                          ),
                          if (sub.isNotEmpty) ...[
                            const SizedBox(height: 2),
                            Text(
                              sub,
                              maxLines: 1,
                              overflow: TextOverflow.ellipsis,
                              style: theme.textTheme.bodyMedium?.copyWith(
                                color: cs.onSurfaceVariant,
                              ),
                            ),
                          ],
                          const SizedBox(height: 4),
                          Text(
                            state,
                            key: const Key('book-menu-state'),
                            maxLines: 2,
                            overflow: TextOverflow.ellipsis,
                            style: theme.textTheme.bodySmall?.copyWith(
                              color: cs.onSurfaceVariant,
                            ),
                          ),
                        ],
                      ),
                    ),
                  ],
                ),
              ),
              const Divider(height: 1),
              const SizedBox(height: 8),
              // Every entry changes the book on the computer: offline, one
              // line saying so instead of a column of greyed-out rows.
              if (!connected)
                Padding(
                  key: const Key('book-menu-offline'),
                  padding: const EdgeInsets.fromLTRB(24, 12, 24, 16),
                  child: Row(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      Icon(Icons.wifi_off_rounded, color: cs.onSurfaceVariant),
                      const SizedBox(width: 16),
                      Expanded(
                        child: Column(
                          crossAxisAlignment: CrossAxisAlignment.start,
                          children: [
                            Text(
                              'Connect to your computer to change this book',
                              style: theme.textTheme.bodyLarge,
                            ),
                            const SizedBox(height: 2),
                            Text(
                              'Make sure Kotoba is open on your computer and '
                              'on the same Wi-Fi.',
                              style: theme.textTheme.bodyMedium?.copyWith(
                                color: cs.onSurfaceVariant,
                              ),
                            ),
                          ],
                        ),
                      ),
                    ],
                  ),
                )
              else
                for (final a in actions) ...[
                  // Three groups: the book's state and audio, organizing
                  // it, and upkeep (re-extract, delete).
                  if (a != actions.first &&
                      (a == BookMenuAction.collections ||
                          a == BookMenuAction.reextract ||
                          (a == BookMenuAction.delete &&
                              !actions.contains(BookMenuAction.reextract))))
                    const Divider(height: 17, indent: 24, endIndent: 24),
                  _MenuEntry(action: a, hint: _hint(a), enabled: true),
                ],
            ],
          ),
        ),
      );
    },
  );
}

class _MenuEntry extends StatelessWidget {
  const _MenuEntry({required this.action, this.hint, required this.enabled});
  final BookMenuAction action;
  final String? hint;
  final bool enabled;

  @override
  Widget build(BuildContext context) {
    final cs = Theme.of(context).colorScheme;
    final danger = action == BookMenuAction.delete;
    final color = danger && enabled ? cs.error : null;
    return ListTile(
      key: Key('book-menu-${action.name}'),
      enabled: enabled,
      contentPadding: const EdgeInsets.symmetric(horizontal: 24),
      leading: Icon(_icon(action), color: color),
      title: Text(
        bookMenuLabel(action),
        style: color == null ? null : TextStyle(color: color),
      ),
      subtitle: hint == null ? null : Text(hint!),
      onTap: () => Navigator.pop(context, action),
    );
  }
}

/// Asks before moving [doc] to the computer's Trash. True = delete.
Future<bool> confirmDeleteBook(BuildContext context, DocSummary doc) async {
  final ok = await showConfirmDialog(
    context,
    key: const Key('confirm-delete-book'),
    title: 'Delete “${doc.title}”?',
    message:
        'It moves to the Trash in Kotoba on your computer, where you can '
        'restore it for 7 days. If it is on this phone, it stays in the '
        'Library until you remove it there.',
    confirmLabel: 'Delete',
    confirmKey: const Key('confirm-delete'),
    destructive: true,
  );
  return ok == true;
}

/// Asks before moving [count] selected books to the computer's Trash.
Future<bool> confirmDeleteBooks(BuildContext context, int count) async {
  final noun = count == 1 ? '1 book' : '$count books';
  final ok = await showConfirmDialog(
    context,
    key: const Key('confirm-delete-books'),
    title: 'Delete $noun?',
    message:
        '${count == 1 ? 'It moves' : 'They move'} to the Trash in Kotoba on '
        'your computer, where you can restore '
        '${count == 1 ? 'it' : 'them'} for 7 days. Books on this phone stay '
        'in the Library until you remove them there.',
    confirmLabel: 'Delete $noun',
    confirmKey: const Key('confirm-delete'),
    destructive: true,
  );
  return ok == true;
}

/// Selection mode's More sheet: the bulk actions the action bar has no room
/// for. Returns the chosen one.
enum SelectionMoreAction { finish, unfinish, dequeue, reextract, delete }

Future<SelectionMoreAction?> showSelectionMore(
  BuildContext context, {
  required int count,
  required bool anyQueued,
}) => showSheet<SelectionMoreAction>(
  context,
  isScrollControlled: false,
  safeArea: false,
  builder: (ctx) {
    final theme = Theme.of(ctx);
    final error = theme.colorScheme.error;
    Widget entry(
      SelectionMoreAction a,
      IconData icon,
      String label, {
      String? hint,
      Color? color,
    }) => ListTile(
      key: Key('selection-more-${a.name}'),
      contentPadding: const EdgeInsets.symmetric(horizontal: 24),
      leading: Icon(icon, color: color),
      title: Text(label, style: color == null ? null : TextStyle(color: color)),
      subtitle: hint == null ? null : Text(hint),
      onTap: () => Navigator.pop(ctx, a),
    );
    return SafeArea(
      child: Column(
        key: const Key('selection-more-sheet'),
        mainAxisSize: MainAxisSize.min,
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Padding(
            padding: const EdgeInsets.fromLTRB(24, 0, 24, 8),
            child: Text(
              count == 1 ? '1 book selected' : '$count books selected',
              style: theme.textTheme.titleMedium,
            ),
          ),
          entry(
            SelectionMoreAction.finish,
            Icons.check_circle_outline_rounded,
            'Mark as finished',
          ),
          entry(
            SelectionMoreAction.unfinish,
            Icons.undo_rounded,
            'Mark as unfinished',
          ),
          if (anyQueued)
            entry(
              SelectionMoreAction.dequeue,
              Icons.remove_circle_outline_rounded,
              'Remove from queue',
              hint: 'The audio made so far is kept',
            ),
          const Divider(height: 17, indent: 24, endIndent: 24),
          entry(
            SelectionMoreAction.reextract,
            Icons.refresh_rounded,
            'Re-extract text',
          ),
          entry(
            SelectionMoreAction.delete,
            Icons.delete_outline_rounded,
            'Delete',
            color: error,
          ),
          const SizedBox(height: 8),
        ],
      ),
    );
  },
);

/// Asks before re-reading [doc]'s file on the computer. True = go ahead.
Future<bool> confirmReextract(BuildContext context) async {
  final ok = await showConfirmDialog(
    context,
    key: const Key('confirm-reextract'),
    title: 'Re-extract the text?',
    message:
        'Your computer reads the book’s file again and rebuilds its chapters '
        'and text. Audio for text that didn’t change is kept.',
    confirmLabel: 'Re-extract',
    confirmKey: const Key('confirm-reextract-go'),
  );
  return ok == true;
}

/// A sheet with a form that sits above the keyboard.
Future<T?> _formSheet<T>(BuildContext context, Widget child) => showSheet<T>(
  context,
  safeArea: false,
  builder: (ctx) => Padding(
    padding: EdgeInsets.only(bottom: MediaQuery.viewInsetsOf(ctx).bottom),
    child: SafeArea(child: SingleChildScrollView(child: child)),
  ),
);

/// "Edit details": title, author, series and the book's number in it, saved
/// on the computer as overrides (re-extracting never undoes them). Returns
/// the book as the computer now has it, or null when nothing was saved.
Future<DocSummary?> showEditDetailsSheet(
  BuildContext context,
  KotobaApi api,
  DocSummary doc,
) => _formSheet(context, _EditDetails(api: api, doc: doc));

class _EditDetails extends StatefulWidget {
  const _EditDetails({required this.api, required this.doc});
  final KotobaApi api;
  final DocSummary doc;
  @override
  State<_EditDetails> createState() => _EditDetailsState();
}

class _EditDetailsState extends State<_EditDetails> {
  late final _title = TextEditingController(text: widget.doc.title);
  late final _author = TextEditingController(text: widget.doc.author ?? '');
  late final _series = TextEditingController(text: widget.doc.series ?? '');
  late final _index = TextEditingController(
    text: switch (widget.doc.seriesIndex) {
      null => '',
      final i when i == i.roundToDouble() => i.toInt().toString(),
      final i => i.toString(),
    },
  );
  bool _busy = false;
  String? _error;

  @override
  void dispose() {
    for (final c in [_title, _author, _series, _index]) {
      c.dispose();
    }
    super.dispose();
  }

  double? get _indexValue {
    final t = _index.text.trim().replaceAll(',', '.');
    return t.isEmpty ? null : double.tryParse(t);
  }

  bool get _indexInvalid {
    if (_index.text.trim().isEmpty) return false;
    final v = _indexValue;
    return v == null || v < 0 || !v.isFinite;
  }

  Future<void> _save() async {
    final d = widget.doc;
    final update = <String, Object?>{
      if (_title.text.trim() != d.title) 'title': _title.text.trim(),
      if (_author.text.trim() != (d.author ?? ''))
        'author': _author.text.trim().isEmpty ? null : _author.text.trim(),
      if (_series.text.trim() != (d.series ?? ''))
        'series': _series.text.trim().isEmpty ? null : _series.text.trim(),
      if (_indexValue != d.seriesIndex) 'series_index': _indexValue,
    };
    if (update.isEmpty) return Navigator.pop(context);
    setState(() {
      _busy = true;
      _error = null;
    });
    try {
      final saved = await widget.api.updateDetails(d.id, update);
      if (mounted) Navigator.pop(context, saved);
    } catch (_) {
      if (mounted) {
        setState(() {
          _busy = false;
          _error = "Couldn't save. Check the connection to your computer.";
        });
      }
    }
  }

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final canSave = !_busy && _title.text.trim().isNotEmpty && !_indexInvalid;
    InputDecoration deco(String label, {String? error}) => InputDecoration(
      labelText: label,
      errorText: error,
      border: const OutlineInputBorder(),
    );
    return Padding(
      key: const Key('edit-details'),
      padding: const EdgeInsets.fromLTRB(24, 0, 24, 16),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Text('Edit details', style: theme.textTheme.titleLarge),
          const SizedBox(height: 4),
          Text(
            'Kept when the text is extracted again.',
            style: theme.textTheme.bodyMedium?.copyWith(
              color: theme.colorScheme.onSurfaceVariant,
            ),
          ),
          const SizedBox(height: 20),
          TextField(
            key: const Key('edit-title'),
            controller: _title,
            decoration: deco(
              'Title',
              error: _title.text.trim().isEmpty ? 'A book needs a title' : null,
            ),
            textInputAction: TextInputAction.next,
            textCapitalization: TextCapitalization.sentences,
            onChanged: (_) => setState(() {}),
          ),
          const SizedBox(height: 12),
          TextField(
            key: const Key('edit-author'),
            controller: _author,
            decoration: deco('Author'),
            textInputAction: TextInputAction.next,
            textCapitalization: TextCapitalization.words,
          ),
          const SizedBox(height: 12),
          Row(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              Expanded(
                child: TextField(
                  key: const Key('edit-series'),
                  controller: _series,
                  decoration: deco('Series'),
                  textInputAction: TextInputAction.next,
                  textCapitalization: TextCapitalization.words,
                ),
              ),
              const SizedBox(width: 12),
              SizedBox(
                width: 96,
                child: TextField(
                  key: const Key('edit-index'),
                  controller: _index,
                  decoration: deco(
                    'Number',
                    error: _indexInvalid ? 'Not a number' : null,
                  ),
                  keyboardType: const TextInputType.numberWithOptions(
                    decimal: true,
                  ),
                  textInputAction: TextInputAction.done,
                  onChanged: (_) => setState(() {}),
                  onSubmitted: (_) => canSave ? _save() : null,
                ),
              ),
            ],
          ),
          if (_error != null) ...[
            const SizedBox(height: 12),
            Text(_error!, style: TextStyle(color: theme.colorScheme.error)),
          ],
          const SizedBox(height: 20),
          Row(
            mainAxisAlignment: MainAxisAlignment.end,
            children: [
              TextButton(
                onPressed: _busy ? null : () => Navigator.pop(context),
                child: const Text('Cancel'),
              ),
              const SizedBox(width: 8),
              FilledButton(
                key: const Key('edit-save'),
                onPressed: canSave ? _save : null,
                child: Text(_busy ? 'Saving…' : 'Save'),
              ),
            ],
          ),
        ],
      ),
    );
  }
}

/// "Add to collection…": with one book, a switch per collection (on = the
/// book is on it), applied at once; with several, tapping a collection adds
/// them all to it. Either way a field at the bottom starts a new collection
/// that the book(s) go straight into. Returns whether anything changed;
/// [onAdded] hears the collection a multi-book add went to.
Future<bool> showAddToCollectionSheet(
  BuildContext context,
  KotobaApi api, {
  required List<DocSummary> docs,
  required List<PhoneCollection> collections,
  void Function(String name)? onAdded,
}) async {
  final changed = await _formSheet<bool>(
    context,
    _AddToCollection(
      api: api,
      docs: docs,
      collections: collections,
      onAdded: onAdded,
    ),
  );
  return changed == true;
}

class _AddToCollection extends StatefulWidget {
  const _AddToCollection({
    required this.api,
    required this.docs,
    required this.collections,
    this.onAdded,
  });
  final KotobaApi api;
  final List<DocSummary> docs;
  final List<PhoneCollection> collections;
  final void Function(String name)? onAdded;
  @override
  State<_AddToCollection> createState() => _AddToCollectionState();
}

class _AddToCollectionState extends State<_AddToCollection> {
  late final List<PhoneCollection> _collections = [...widget.collections];
  late final Set<String> _member = widget.docs.length == 1
      ? {...widget.docs.single.collectionIds}
      : {};
  final _pending = <String>{};
  final _name = TextEditingController();
  bool _changed = false;
  bool _busy = false;
  String? _error;

  bool get _single => widget.docs.length == 1;

  @override
  void dispose() {
    _name.dispose();
    super.dispose();
  }

  void _failed() {
    if (!mounted) return;
    setState(() {
      _error =
          "Couldn't change the collection. Check the connection to your "
          'computer.';
    });
  }

  Future<void> _toggle(PhoneCollection c, bool on) async {
    if (_pending.contains(c.id)) return;
    setState(() {
      _pending.add(c.id);
      _error = null;
      on ? _member.add(c.id) : _member.remove(c.id);
    });
    try {
      await widget.api.setInCollection(c.id, widget.docs.single.id, on);
      _changed = true;
    } catch (_) {
      on ? _member.remove(c.id) : _member.add(c.id);
      _failed();
    } finally {
      if (mounted) setState(() => _pending.remove(c.id));
    }
  }

  Future<void> _addAll(PhoneCollection c) async {
    setState(() {
      _busy = true;
      _error = null;
    });
    try {
      for (final d in widget.docs) {
        await widget.api.setInCollection(c.id, d.id, true);
      }
      widget.onAdded?.call(c.name);
      if (mounted) Navigator.pop(context, true);
    } catch (_) {
      _changed = true;
      if (mounted) setState(() => _busy = false);
      _failed();
    }
  }

  Future<void> _create() async {
    final name = _name.text.trim();
    if (name.isEmpty || _busy) return;
    setState(() {
      _busy = true;
      _error = null;
    });
    try {
      final c = await widget.api.createCollection(name);
      _changed = true;
      _name.clear();
      if (_single) {
        setState(() {
          _collections.add(c);
          _busy = false;
        });
        await _toggle(c, true);
      } else {
        await _addAll(c);
      }
    } catch (_) {
      if (mounted) setState(() => _busy = false);
      _failed();
    }
  }

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final n = widget.docs.length;
    return PopScope(
      canPop: false,
      onPopInvokedWithResult: (didPop, _) {
        if (!didPop) Navigator.pop(context, _changed);
      },
      child: Column(
        key: const Key('add-to-collection'),
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Padding(
            padding: const EdgeInsets.fromLTRB(24, 0, 24, 8),
            child: Text(
              _single ? 'Add to collection' : 'Add $n books to a collection',
              style: theme.textTheme.titleLarge,
            ),
          ),
          if (_collections.isEmpty)
            Padding(
              padding: const EdgeInsets.fromLTRB(24, 8, 24, 8),
              child: Text(
                'No collections yet. Start one below.',
                style: theme.textTheme.bodyMedium?.copyWith(
                  color: theme.colorScheme.onSurfaceVariant,
                ),
              ),
            ),
          for (final c in _collections)
            _single
                ? SwitchListTile(
                    key: Key('collection-${c.id}'),
                    contentPadding: const EdgeInsets.symmetric(horizontal: 24),
                    title: Text(c.name),
                    value: _member.contains(c.id),
                    onChanged: _pending.contains(c.id)
                        ? null
                        : (on) => _toggle(c, on),
                  )
                : ListTile(
                    key: Key('collection-${c.id}'),
                    contentPadding: const EdgeInsets.symmetric(horizontal: 24),
                    leading: const Icon(Icons.collections_bookmark_outlined),
                    title: Text(c.name),
                    enabled: !_busy,
                    onTap: () => _addAll(c),
                  ),
          Padding(
            padding: const EdgeInsets.fromLTRB(24, 12, 24, 0),
            child: Row(
              children: [
                Expanded(
                  child: TextField(
                    key: const Key('new-collection-name'),
                    controller: _name,
                    decoration: const InputDecoration(
                      labelText: 'New collection',
                      border: OutlineInputBorder(),
                    ),
                    textCapitalization: TextCapitalization.sentences,
                    textInputAction: TextInputAction.done,
                    onChanged: (_) => setState(() {}),
                    onSubmitted: (_) => _create(),
                  ),
                ),
                const SizedBox(width: 12),
                FilledButton.tonal(
                  key: const Key('create-collection'),
                  onPressed: _busy || _name.text.trim().isEmpty
                      ? null
                      : _create,
                  child: const Text('Add'),
                ),
              ],
            ),
          ),
          if (_error != null)
            Padding(
              padding: const EdgeInsets.fromLTRB(24, 12, 24, 0),
              child: Text(
                _error!,
                style: TextStyle(color: theme.colorScheme.error),
              ),
            ),
          Padding(
            padding: const EdgeInsets.fromLTRB(16, 8, 16, 8),
            child: Align(
              alignment: Alignment.centerRight,
              child: TextButton(
                key: const Key('collections-done'),
                onPressed: () => Navigator.pop(context, _changed),
                child: const Text('Done'),
              ),
            ),
          ),
        ],
      ),
    );
  }
}

/// "Manage collections": rename or remove the computer's collections, or
/// start a new one. Returns whether anything changed.
Future<bool> showManageCollectionsSheet(
  BuildContext context,
  KotobaApi api,
  List<PhoneCollection> collections,
) async {
  final changed = await _formSheet<bool>(
    context,
    _ManageCollections(api: api, collections: collections),
  );
  return changed == true;
}

class _ManageCollections extends StatefulWidget {
  const _ManageCollections({required this.api, required this.collections});
  final KotobaApi api;
  final List<PhoneCollection> collections;
  @override
  State<_ManageCollections> createState() => _ManageCollectionsState();
}

class _ManageCollectionsState extends State<_ManageCollections> {
  late List<PhoneCollection> _collections = [...widget.collections];
  final _name = TextEditingController();
  bool _changed = false;
  bool _busy = false;
  String? _error;

  @override
  void dispose() {
    _name.dispose();
    super.dispose();
  }

  Future<void> _run(Future<void> Function() fn) async {
    setState(() {
      _busy = true;
      _error = null;
    });
    try {
      await fn();
      _changed = true;
    } catch (_) {
      _error =
          "Couldn't change the collections. Check the connection to "
          'your computer.';
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  Future<void> _create() async {
    final name = _name.text.trim();
    if (name.isEmpty || _busy) return;
    await _run(() async {
      final c = await widget.api.createCollection(name);
      _name.clear();
      _collections = [..._collections, c];
    });
  }

  Future<void> _rename(PhoneCollection c) async {
    final name = await showTextInputDialog(
      context,
      title: 'Rename collection',
      label: 'Name',
      confirmLabel: 'Rename',
      initial: c.name,
      fieldKey: const Key('rename-collection'),
    );
    if (name == null || name == c.name || !mounted) return;
    await _run(() async {
      final renamed = await widget.api.renameCollection(c.id, name);
      _collections = [for (final x in _collections) x.id == c.id ? renamed : x];
    });
  }

  Future<void> _delete(PhoneCollection c) async {
    final ok = await showConfirmDialog(
      context,
      key: const Key('confirm-delete-collection'),
      title: 'Remove “${c.name}”?',
      message: 'Only the collection goes; its books stay in your library.',
      confirmLabel: 'Remove',
      confirmKey: const Key('confirm-delete-collection-go'),
    );
    if (ok != true || !mounted) return;
    await _run(() async {
      await widget.api.deleteCollection(c.id);
      _collections = [
        for (final x in _collections)
          if (x.id != c.id) x,
      ];
    });
  }

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    return PopScope(
      canPop: false,
      onPopInvokedWithResult: (didPop, _) {
        if (!didPop) Navigator.pop(context, _changed);
      },
      child: Column(
        key: const Key('manage-collections'),
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Padding(
            padding: const EdgeInsets.fromLTRB(24, 0, 24, 8),
            child: Text('Collections', style: theme.textTheme.titleLarge),
          ),
          if (_collections.isEmpty)
            Padding(
              padding: const EdgeInsets.fromLTRB(24, 8, 24, 8),
              child: Text(
                'Group books into collections of your own; they show up as '
                'shelves above the library.',
                style: theme.textTheme.bodyMedium?.copyWith(
                  color: theme.colorScheme.onSurfaceVariant,
                ),
              ),
            ),
          for (final c in _collections)
            ListTile(
              key: Key('manage-${c.id}'),
              contentPadding: const EdgeInsets.only(left: 24, right: 8),
              title: Text(c.name),
              trailing: Row(
                mainAxisSize: MainAxisSize.min,
                children: [
                  IconButton(
                    tooltip: 'Rename ${c.name}',
                    icon: const Icon(Icons.edit_outlined),
                    onPressed: _busy ? null : () => _rename(c),
                  ),
                  IconButton(
                    tooltip: 'Remove ${c.name}',
                    icon: const Icon(Icons.delete_outline_rounded),
                    onPressed: _busy ? null : () => _delete(c),
                  ),
                ],
              ),
            ),
          Padding(
            padding: const EdgeInsets.fromLTRB(24, 12, 24, 0),
            child: Row(
              children: [
                Expanded(
                  child: TextField(
                    key: const Key('new-collection-name'),
                    controller: _name,
                    decoration: const InputDecoration(
                      labelText: 'New collection',
                      border: OutlineInputBorder(),
                    ),
                    textCapitalization: TextCapitalization.sentences,
                    textInputAction: TextInputAction.done,
                    onChanged: (_) => setState(() {}),
                    onSubmitted: (_) => _create(),
                  ),
                ),
                const SizedBox(width: 12),
                FilledButton.tonal(
                  key: const Key('create-collection'),
                  onPressed: _busy || _name.text.trim().isEmpty
                      ? null
                      : _create,
                  child: const Text('Add'),
                ),
              ],
            ),
          ),
          if (_error != null)
            Padding(
              padding: const EdgeInsets.fromLTRB(24, 12, 24, 0),
              child: Text(
                _error!,
                style: TextStyle(color: theme.colorScheme.error),
              ),
            ),
          Padding(
            padding: const EdgeInsets.fromLTRB(16, 8, 16, 8),
            child: Align(
              alignment: Alignment.centerRight,
              child: TextButton(
                key: const Key('collections-done'),
                onPressed: () => Navigator.pop(context, _changed),
                child: const Text('Done'),
              ),
            ),
          ),
        ],
      ),
    );
  }
}
