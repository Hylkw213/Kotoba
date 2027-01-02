import 'dart:async';

import 'package:flutter/material.dart';

import '../deps.dart';
import '../logic/learning_pair.dart';
import '../logic/prepare_estimate.dart';
import '../protocol/learning.dart' show ReferenceState, ReferenceStatus;
import '../protocol/models.dart';
import '../ui/ui.dart';
import 'cover.dart';
import 'dictionary_offer.dart';
import '../theme/tokens.dart';

/// A book in Learning: how matching or translating it is coming along, its
/// dictionary, and into the book. Asks the computer again while it works.
class LearningAdded extends StatefulWidget {
  const LearningAdded({
    super.key,
    required this.book,
    required this.onChoose,
    required this.onRead,
  });
  final DocSummary book;

  /// Another translation, or a first one.
  final VoidCallback onChoose;
  final VoidCallback onRead;

  @override
  State<LearningAdded> createState() => _LearningAddedState();
}

class _LearningAddedState extends State<LearningAdded> {
  ReferenceState? _reference;
  bool _known = false;
  bool _acting = false;
  Timer? _timer;

  String? get _language => primaryLanguage(widget.book.language);

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addPostFrameCallback((_) => _tick());
  }

  @override
  void dispose() {
    _timer?.cancel();
    super.dispose();
  }

  /// Reads everything that can change, and comes back while any of it does.
  Future<void> _tick() async {
    _timer?.cancel();
    if (!mounted) return;
    final app = Deps.of(context).app;
    final api = app.isConnected ? app.api : null;
    var ok = false;
    if (api != null) {
      try {
        final r = await api.getReference(widget.book.id);
        ok = true;
        if (!mounted) return;
        setState(() {
          _reference = r;
          _known = true;
        });
      } on ApiException {
        ok = true;
        if (mounted) setState(() => _known = true);
      } catch (e) {
        app.noteTransportError(e);
      }
    }
    if (!mounted) return;
    if (!ok || !_known || (_reference?.isBusy ?? false)) {
      _timer = Timer(const Duration(seconds: 2), _tick);
    }
  }

  Future<void> _act(Future<void> Function() what) async {
    if (_acting) return;
    final app = Deps.of(context).app;
    setState(() => _acting = true);
    try {
      await what();
    } catch (e) {
      app.noteTransportError(e);
      if (mounted) {
        showMessage(
          context,
          "Couldn't reach your computer. Check that Kotoba is open.",
        );
      }
    }
    if (!mounted) return;
    setState(() => _acting = false);
    await _tick();
  }

  Future<void> _remove() async {
    final api = Deps.of(context).app.api;
    if (api == null) return;
    final ok = await showConfirmDialog(
      context,
      title: 'Remove the translation?',
      message:
          'The book stays in Learning. The other book, if there is one, stays '
          'in your library.',
      confirmLabel: 'Remove',
      confirmKey: const Key('confirm-remove-translation'),
      destructive: true,
    );
    if (ok) await _act(() => api.removeReference(widget.book.id));
  }

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final muted = theme.textTheme.bodyMedium?.copyWith(
      color: theme.colorScheme.onSurfaceVariant,
    );
    final r = _reference, l = _language;
    final wrong = r != null && looksWrong(r);
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        Expanded(
          child: ListView(
            padding: const EdgeInsets.all(Space.s7),
            children: [
              Row(
                children: [
                  CoverImage(widget.book, width: 72, height: 108),
                  const SizedBox(width: Space.s7),
                  Expanded(
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        Text(
                          ownDirection(widget.book.title),
                          style: theme.textTheme.titleMedium,
                        ),
                        if ((widget.book.author ?? '').isNotEmpty)
                          Text(widget.book.author!, style: muted),
                      ],
                    ),
                  ),
                ],
              ),
              const SizedBox(height: Space.s7),
              if (!_known)
                const TaskProgress(label: 'Asking your computer…')
              else if (r == null)
                Text('It has no translation yet.', style: muted)
              else
                ..._progress(context, r, muted),
              if (_known && !wrong) ...[
                const SizedBox(height: Space.s9),
                Text(
                  'Tap a word in the book to see what it means.',
                  style: muted,
                ),
                if (l != null) ...[
                  const SizedBox(height: Space.s4),
                  DictionaryOffer(
                    language: l,
                    api: () {
                      final app = Deps.of(context).app;
                      return app.isConnected ? app.api : null;
                    },
                  ),
                ],
              ],
              if (_known) ...[
                const SizedBox(height: Space.s7),
                if (!wrong)
                  Align(
                    alignment: Alignment.centerLeft,
                    child: TextButton.icon(
                      key: const Key('added-choose'),
                      onPressed: _acting ? null : widget.onChoose,
                      icon: const Icon(Icons.translate_rounded),
                      label: Text(
                        r == null
                            ? 'Add a translation'
                            : 'Choose another translation',
                      ),
                    ),
                  ),
                if (r != null)
                  Align(
                    alignment: Alignment.centerLeft,
                    child: TextButton.icon(
                      key: const Key('added-remove'),
                      onPressed: _acting ? null : _remove,
                      icon: const Icon(Icons.close_rounded),
                      label: const Text('Remove the translation'),
                    ),
                  ),
              ],
            ],
          ),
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
              if (wrong) ...[
                FilledButton(
                  key: const Key('added-choose'),
                  onPressed: _acting ? null : widget.onChoose,
                  child: const Text('Choose another translation'),
                ),
                TextButton(
                  key: const Key('added-read'),
                  onPressed: widget.onRead,
                  child: const Text('Start reading'),
                ),
              ] else
                FilledButton(
                  key: const Key('added-read'),
                  onPressed: widget.onRead,
                  child: const Text('Start reading'),
                ),
            ],
          ),
        ),
      ],
    );
  }

  List<Widget> _progress(
    BuildContext context,
    ReferenceState r,
    TextStyle? muted,
  ) {
    final into = languageName(r.language);
    final theme = Theme.of(context);
    final error = theme.textTheme.bodyMedium?.copyWith(
      color: theme.colorScheme.error,
    );
    final matched = ((r.covered ?? 0) * 100).round();
    if (r.status == ReferenceStatus.failed) {
      return [
        Text(
          "The $into text couldn't be made: ${r.error ?? 'unknown error'}",
          style: error,
        ),
        const SizedBox(height: Space.s4),
        Align(
          alignment: Alignment.centerLeft,
          child: OutlinedButton(
            key: const Key('added-retry'),
            onPressed: _acting
                ? null
                : () {
                    final api = Deps.of(context).app.api;
                    if (api == null) return;
                    unawaited(_act(() => api.retryReference(widget.book.id)));
                  },
            child: const Text('Try again'),
          ),
        ),
      ];
    }
    if (r.isBusy) {
      return [
        TaskProgress(
          label: switch (r.stage) {
            'downloading' => 'Downloading the model',
            'matching' => 'Matching the sentences',
            'translating' => 'Translating into $into',
            _ when r.status == ReferenceStatus.waiting => 'Next in line…',
            _ => 'Starting…',
          },
          fraction: r.percent == null ? null : r.percent! / 100,
        ),
        const SizedBox(height: Space.s4),
        Text(
          r.machine
              ? 'You can start reading: the translation comes in as it is '
                    'made, from your place on. Your computer goes on with it '
                    'when you leave this page.'
              : 'This takes a minute or so for a novel. You can start '
                    'reading: the translation comes in when it is ready.',
          style: muted,
        ),
      ];
    }
    if (looksWrong(r)) {
      return [
        Text(
          'Only $matched% of the sentences are in '
          '“${ownDirection(r.bookTitle ?? 'the other book')}”. These don\'t look like the '
          'same book.',
          key: const Key('added-wrong'),
          style: error,
        ),
      ];
    }
    return [
      Row(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Icon(Icons.check_circle_rounded, color: theme.colorScheme.primary),
          const SizedBox(width: Space.s6),
          Expanded(
            child: Text(
              r.machine
                  ? 'Ready, with a machine translation into $into.'
                  : r.covered == null
                  ? 'Ready, with “${ownDirection(r.bookTitle ?? 'the other book')}” in '
                        '$into.'
                  : 'Ready. $matched% of the sentences have their $into '
                        'under them.',
              style: theme.textTheme.bodyLarge,
            ),
          ),
        ],
      ),
    ];
  }
}
