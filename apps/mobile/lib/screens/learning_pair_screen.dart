// "Add a book to learn with" (#325): the book, and the same book in a
// language the user reads (or a machine translation), then how matching or
// translating them is coming along. The desktop's AddToLearningDialog.
import 'dart:async';

import 'package:flutter/material.dart';

import '../deps.dart';
import '../logic/learning_pair.dart' show sizeText;
import '../logic/library_view.dart' show filterDocs;
import '../logic/prepare_estimate.dart';
import '../protocol/models.dart';
import '../state/add_books.dart' show BookFile, pickBookFiles;
import '../state/app_state.dart' show ConnStatus;
import '../state/learning_pair_model.dart';
import '../ui/ui.dart';
import '../widgets/cover.dart';
import '../widgets/error_state.dart';
import '../widgets/learning_added.dart';
import '../theme/tokens.dart';

/// Opens it. [book] is the one to learn from when that is known; one that is
/// in Learning already shows its translation first. Returns the book to
/// open when the user chose to start reading. [file] is one that only the
/// phone has: it goes to the computer, which finds its language.
Future<DocSummary?> showLearningPair(
  BuildContext context, {
  DocSummary? book,
  BookFile? file,
}) {
  return Navigator.of(context).push(
    MaterialPageRoute<DocSummary>(
      builder: (_) => LearningPairScreen(book: book, file: file),
    ),
  );
}

class LearningPairScreen extends StatefulWidget {
  const LearningPairScreen({super.key, this.book, this.file});
  final DocSummary? book;
  final BookFile? file;
  @override
  State<LearningPairScreen> createState() => _LearningPairScreenState();
}

class _LearningPairScreenState extends State<LearningPairScreen> {
  LearningPairModel? _model;

  /// The book in Learning whose translation is shown; null while choosing.
  DocSummary? _added;

  /// Just added now, not opened from the book's menu.
  bool _isNew = false;

  @override
  void initState() {
    super.initState();
    if (widget.book?.learning ?? false) _added = widget.book;
  }

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    if (_added != null || _model != null) return;
    final m = _model = _newModel(widget.book, fixed: false);
    if (widget.file case final f?) unawaited(m.take([f]));
  }

  LearningPairModel _newModel(DocSummary? book, {required bool fixed}) {
    final deps = Deps.of(context);
    return LearningPairModel(
      app: deps.app,
      uploads: deps.uploads,
      book: book,
      fixed: fixed,
    );
  }

  @override
  void dispose() {
    _model?.dispose();
    super.dispose();
  }

  void _chooseAnother() => setState(() {
    _model?.dispose();
    _model = _newModel(_added, fixed: true);
  });

  void _backToAdded() => setState(() {
    _model?.dispose();
    _model = null;
  });

  Future<void> _start({required bool translation}) async {
    final m = _model!;
    if (!await m.start(translation: translation) || !mounted) return;
    final deps = Deps.of(context);
    deps.player?.refreshLearning();
    // Added from the phone, so it is in the phone's Library, read or not.
    if (m.ourBook case final book? when !m.fixed) {
      unawaited(deps.downloads.library.add(book));
      unawaited(deps.downloads.texts.fetch(book));
    }
    setState(() {
      _added = m.ourBook;
      _isNew = _isNew || !m.fixed;
      _model = null;
    });
    // Still listening while this frame is drawn.
    WidgetsBinding.instance.addPostFrameCallback((_) => m.dispose());
  }

  @override
  Widget build(BuildContext context) {
    final m = _model, added = _added;
    return PopScope(
      canPop: m == null || added == null,
      onPopInvokedWithResult: (didPop, _) {
        if (!didPop) _backToAdded();
      },
      child: Scaffold(
        appBar: AppBar(
          title: Text(
            m == null
                ? (_isNew ? 'Added to Languages' : 'Translation')
                : added != null
                ? 'Choose a translation'
                : 'Add a language book',
          ),
        ),
        body: SafeArea(
          top: false,
          child: m == null
              ? LearningAdded(
                  key: ValueKey(added!.id),
                  book: added,
                  onChoose: _chooseAnother,
                  onRead: () => Navigator.pop(context, added),
                )
              : ListenableBuilder(
                  listenable: m,
                  builder: (context, _) => _form(context, m),
                ),
        ),
      ),
    );
  }

  Widget _form(BuildContext context, LearningPairModel m) {
    if (m.tooOld) {
      return const ErrorState(
        key: Key('pair-too-old'),
        icon: Icons.system_update_rounded,
        title: 'Update Kotoba on your computer',
        message: 'A newer version there lets you add a book from this phone.',
      );
    }
    if (!m.app.isConnected && !m.loaded) {
      return ErrorState(
        key: const Key('pair-unreachable'),
        icon: Icons.wifi_off_rounded,
        title: "Can't reach Kotoba on your computer",
        message: 'Make sure Kotoba is open and on the same Wi-Fi.',
        onRetry: () => unawaited(m.app.reconnect()),
      );
    }
    if (!m.loaded) return const Loading();
    final tt = Theme.of(context).textTheme;
    final muted = tt.bodyMedium?.copyWith(
      color: Theme.of(context).colorScheme.onSurfaceVariant,
    );
    final problem = m.problem ?? m.mismatch;
    final download = m.download;
    final connected = m.app.isConnected;
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        if (!connected)
          NoticeBanner(
            // Android's file picker puts the app away for a moment.
            message: m.app.status == ConnStatus.connecting
                ? 'Connecting to your computer…'
                : "Can't reach your computer. Waiting for it.",
            icon: Icons.wifi_off_rounded,
            edgeToEdge: true,
          ),
        Expanded(
          child: ListView(
            padding: const EdgeInsets.only(bottom: Space.s7),
            children: [
              if (m.isEmpty)
                Padding(
                  padding: const EdgeInsets.fromLTRB(
                    Space.s7,
                    Space.s4,
                    Space.s7,
                    Space.s2,
                  ),
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      Text(
                        'Have the book in two languages? Choose both files at '
                        'once (hold the first, then tap the second), and '
                        'Kotoba sees which is which.',
                        style: muted,
                      ),
                      const SizedBox(height: Space.s6),
                      FilledButton.tonalIcon(
                        key: const Key('pair-both-files'),
                        onPressed: () => _files(m),
                        icon: const Icon(Icons.file_copy_outlined),
                        label: const Text('Choose both files'),
                      ),
                    ],
                  ),
                ),
              const SectionHeader('In the language you are learning'),
              _place(context, m, PairSide.ours),
              if (!m.fixed && !m.isEmpty && m.theirs is! MachinePlace)
                Center(
                  child: IconButton(
                    key: const Key('pair-swap'),
                    tooltip: 'Swap the two books',
                    icon: const Icon(Icons.swap_vert_rounded),
                    onPressed: m.swap,
                  ),
                ),
              const SectionHeader('In a language you read'),
              _place(context, m, PairSide.theirs),
              if (m.noVoice)
                Padding(
                  padding: const EdgeInsets.fromLTRB(
                    Space.s7,
                    Space.s6,
                    Space.s7,
                    0,
                  ),
                  child: Text(
                    'No voice model on your computer speaks '
                    '${languageName(m.language!)}, so you can read this book '
                    'but not listen to it there.',
                    style: muted,
                  ),
                ),
            ],
          ),
        ),
        if (problem != null)
          NoticeBanner(
            key: const Key('pair-problem'),
            message: problem,
            icon: Icons.error_outline_rounded,
            isError: true,
          ),
        Padding(
          padding: const EdgeInsets.fromLTRB(
            Space.s7,
            Space.s4,
            Space.s7,
            Space.s7,
          ),
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.stretch,
            children: [
              if (download != null)
                Padding(
                  padding: const EdgeInsets.only(bottom: Space.s4),
                  child: Text(
                    'The first time, your computer downloads what it needs '
                    'for this: ${sizeText(download.sizeMb)}'
                    '${download.license == null ? '' : ' (${download.license})'}.',
                    key: const Key('pair-download'),
                    style: muted,
                  ),
                ),
              FilledButton(
                key: const Key('pair-add'),
                onPressed: connected && m.isComplete && !m.starting
                    ? () => _start(translation: true)
                    : null,
                child: Text(
                  m.fixed ? 'Use this translation' : 'Add to Languages',
                ),
              ),
              if (!m.fixed && m.language != null && m.theirs == null)
                TextButton(
                  key: const Key('pair-add-alone'),
                  onPressed: connected && !m.starting
                      ? () => _start(translation: false)
                      : null,
                  child: const Text('Add without a translation'),
                ),
            ],
          ),
        ),
      ],
    );
  }

  Future<void> _files(LearningPairModel m, [PairSide? side]) async {
    final files = await pickBookFiles();
    if (mounted && identical(m, _model)) await m.take(files, side);
  }

  Future<void> _library(LearningPairModel m, PairSide side) async {
    final book = await Navigator.of(context).push(
      MaterialPageRoute<DocSummary>(
        builder: (_) => _BookPicker(
          title: side == PairSide.ours
              ? 'Book to learn from'
              : 'Its translation',
          books: m.candidates(side),
          empty: side == PairSide.ours
              ? 'There is no book to learn from in your library yet.'
              : 'There is no book in another language in your library yet.',
        ),
      ),
    );
    if (book != null && mounted && identical(m, _model)) {
      m.put(side, BookPlace(book.id));
    }
  }

  Widget _place(BuildContext context, LearningPairModel m, PairSide side) {
    final place = side == PairSide.ours ? m.ours : m.theirs;
    final doc = side == PairSide.ours ? m.ourBook : m.theirBook;
    final clear = m.fixed && side == PairSide.ours
        ? null
        : () => m.put(side, null);
    return Card(
      key: Key('pair-${side.name}'),
      child: Padding(
        padding: const EdgeInsets.all(Space.s7),
        child: switch (place) {
          null => _empty(context, m, side),
          MachinePlace() => _machine(context, m),
          FilePlace() || BookPlace() => _placed(context, m, place, doc, clear),
        },
      ),
    );
  }

  Widget _empty(BuildContext context, LearningPairModel m, PairSide side) {
    final muted = Theme.of(context).textTheme.bodyMedium?.copyWith(
      color: Theme.of(context).colorScheme.onSurfaceVariant,
    );
    final guesses = side == PairSide.theirs ? m.guesses : const <DocSummary>[];
    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        if (guesses.isNotEmpty) ...[
          Text('Is it one of these?', style: muted),
          for (final d in guesses)
            _BookRow(
              d,
              key: Key('pair-guess-${d.id}'),
              onTap: () => m.put(side, BookPlace(d.id)),
            ),
          const SizedBox(height: Space.s4),
        ],
        Wrap(
          spacing: Space.s4,
          runSpacing: Space.s2,
          children: [
            OutlinedButton.icon(
              key: Key('pair-library-${side.name}'),
              onPressed: () => _library(m, side),
              icon: const Icon(Icons.menu_book_outlined),
              label: const Text('From the library'),
            ),
            OutlinedButton.icon(
              key: Key('pair-file-${side.name}'),
              onPressed: () => _files(m, side),
              icon: const Icon(Icons.upload_file_rounded),
              label: const Text('Choose a file'),
            ),
          ],
        ),
        if (side == PairSide.theirs) ...[
          const SizedBox(height: Space.s6),
          Text("Don't have it?", style: muted),
          TextButton.icon(
            key: const Key('pair-machine'),
            onPressed: m.useMachine,
            icon: const Icon(Icons.translate_rounded),
            label: const Text('Use a machine translation'),
          ),
        ],
      ],
    );
  }

  Widget _machine(BuildContext context, LearningPairModel m) {
    final tt = Theme.of(context).textTheme;
    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        Text('Machine translation', style: tt.titleSmall),
        _LanguageSelect(
          key: const Key('pair-translate-to'),
          label: 'Translate into',
          value: m.translateTo,
          exclude: m.language,
          onChanged: (l) => m.put(PairSide.theirs, MachinePlace(l)),
        ),
        Text(
          'Made on your computer. It makes mistakes, most of all from Chinese '
          'and Japanese. A novel takes half an hour to a few hours, but you '
          'can read what is done meanwhile.',
          style: tt.bodyMedium?.copyWith(
            color: Theme.of(context).colorScheme.onSurfaceVariant,
          ),
        ),
        TextButton(
          key: const Key('pair-clear-theirs'),
          onPressed: () => m.put(PairSide.theirs, null),
          child: const Text('Use a book instead'),
        ),
      ],
    );
  }

  /// A place with a book in it, or one that is still being read in.
  Widget _placed(
    BuildContext context,
    LearningPairModel m,
    PairPlace? place,
    DocSummary? doc,
    VoidCallback? clear,
  ) {
    final tt = Theme.of(context).textTheme;
    final cs = Theme.of(context).colorScheme;
    final file = place is FilePlace ? place : null;
    final failed = LearningPairModel.isUnreadable(doc)
        ? "Your computer couldn't read it."
        : file?.error;
    final ready = doc != null && doc.isReady;
    final item = file?.item;
    return Row(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        if (ready) ...[
          CoverImage(doc, width: 56, height: 84),
          const SizedBox(width: Space.s7),
        ],
        Expanded(
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              Text(
                ownDirection(doc?.title ?? file?.name ?? 'Your book'),
                maxLines: 2,
                overflow: TextOverflow.ellipsis,
                style: tt.titleSmall,
              ),
              if (ready && (doc.author ?? '').isNotEmpty)
                Text(
                  doc.author!,
                  maxLines: 1,
                  overflow: TextOverflow.ellipsis,
                  style: tt.bodySmall?.copyWith(color: cs.onSurfaceVariant),
                ),
              if (failed != null)
                Text(failed, style: tt.bodyMedium?.copyWith(color: cs.error))
              else if (ready)
                _LanguageSelect(
                  key: Key('pair-language-${doc.id}'),
                  label: 'Language of ${doc.title}',
                  value: primaryLanguage(doc.language),
                  onChanged: (l) => m.setLanguage(doc, l),
                )
              else
                Padding(
                  padding: const EdgeInsets.symmetric(vertical: Space.s4),
                  child: item != null && item.docId == null
                      ? TaskProgress(
                          label: item.progress > 0
                              ? 'Sending to your computer'
                              : m.uploads.shortStatus(item),
                          fraction: item.progress > 0 ? item.progress : null,
                        )
                      : const TaskProgress(
                          label: 'Your computer is reading the book…',
                        ),
                ),
              if (clear != null)
                TextButton(
                  onPressed: clear,
                  child: const Text('Choose another'),
                ),
            ],
          ),
        ),
      ],
    );
  }
}

class _LanguageSelect extends StatelessWidget {
  const _LanguageSelect({
    super.key,
    required this.label,
    required this.value,
    required this.onChanged,
    this.exclude,
  });
  final String label;
  final String? value, exclude;
  final ValueChanged<String> onChanged;

  @override
  Widget build(BuildContext context) => Semantics(
    label: label,
    child: DropdownButton<String>(
      value: value,
      isExpanded: true,
      hint: const Text('Choose a language'),
      items: [
        for (final l in languageChoices([value]))
          if (l != exclude)
            DropdownMenuItem(value: l, child: Text(languageName(l))),
      ],
      onChanged: (l) {
        if (l != null && l != value) onChanged(l);
      },
    ),
  );
}

class _BookRow extends StatelessWidget {
  const _BookRow(this.doc, {super.key, required this.onTap, this.inset = 0});
  final DocSummary doc;
  final VoidCallback onTap;
  final double inset;

  @override
  Widget build(BuildContext context) => ItemRow(
    cover: CoverImage(
      doc,
      width: ItemRow.coverWidth,
      height: ItemRow.coverHeight,
    ),
    title: doc.title,
    meta: [
      if ((doc.author ?? '').isNotEmpty) doc.author!,
      if (primaryLanguage(doc.language) case final l?)
        languageName(l)
      else
        'Unknown language',
    ].join(' · '),
    onTap: onTap,
    inset: inset,
  );
}

/// One of the library's books, with a search over them.
class _BookPicker extends StatefulWidget {
  const _BookPicker({
    required this.title,
    required this.books,
    required this.empty,
  });
  final String title, empty;
  final List<DocSummary> books;
  @override
  State<_BookPicker> createState() => _BookPickerState();
}

class _BookPickerState extends State<_BookPicker> {
  String _query = '';

  @override
  Widget build(BuildContext context) {
    final shown = filterDocs(widget.books, _query);
    return Scaffold(
      appBar: AppBar(title: Text(widget.title)),
      body: SafeArea(
        top: false,
        child: Column(
          children: [
            if (widget.books.length > 6)
              Padding(
                padding: const EdgeInsets.fromLTRB(
                  Space.s7,
                  0,
                  Space.s7,
                  Space.s4,
                ),
                child: TextField(
                  key: const Key('pair-search'),
                  decoration: const InputDecoration(
                    prefixIcon: Icon(Icons.search_rounded),
                    hintText: 'Search your books',
                  ),
                  onChanged: (v) => setState(() => _query = v),
                ),
              ),
            Expanded(
              child: shown.isEmpty
                  ? Center(
                      child: Padding(
                        padding: const EdgeInsets.all(Space.s10),
                        child: Text(
                          widget.books.isEmpty
                              ? widget.empty
                              : 'No books match "${_query.trim()}".',
                          textAlign: TextAlign.center,
                        ),
                      ),
                    )
                  : ListView.builder(
                      itemCount: shown.length,
                      itemBuilder: (context, i) => _BookRow(
                        shown[i],
                        key: Key('pick-${shown[i].id}'),
                        inset: 16,
                        onTap: () => Navigator.pop(context, shown[i]),
                      ),
                    ),
            ),
          ],
        ),
      ),
    );
  }
}
