import 'dart:async';
import 'dart:math' as math;

import 'package:flutter/material.dart';

import '../app_message.dart';
import '../deps.dart';
import '../state/add_books.dart';
import '../state/local_books.dart';
import 'pair_screen.dart';
import '../ui/ui.dart';
import '../theme/tokens.dart';

/// The first screen of a phone with nothing on it: pair with a computer, or
/// start with a book and no computer at all. Gone as soon as there is either.
class StartScreen extends StatelessWidget {
  const StartScreen({super.key});

  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context);
    final deps = Deps.of(context);
    Widget about(String text) => Padding(
      padding: const EdgeInsets.only(top: Space.s4),
      child: Text(
        text,
        textAlign: TextAlign.center,
        style: t.textTheme.bodyMedium?.copyWith(
          color: t.colorScheme.onSurfaceVariant,
        ),
      ),
    );
    return Scaffold(
      body: SafeArea(
        child: LayoutBuilder(
          builder: (context, box) => SingleChildScrollView(
            padding: const EdgeInsets.all(Space.s9),
            child: ConstrainedBox(
              constraints: BoxConstraints(
                minHeight: math.max(0, box.maxHeight - 48),
              ),
              child: Center(
                child: ConstrainedBox(
                  constraints: const BoxConstraints(maxWidth: 400),
                  child: Column(
                    mainAxisSize: MainAxisSize.min,
                    crossAxisAlignment: CrossAxisAlignment.stretch,
                    children: [
                      Icon(
                        Icons.menu_book_rounded,
                        size: 64,
                        color: t.colorScheme.onSurfaceVariant,
                      ),
                      const SizedBox(height: Space.s7),
                      Semantics(
                        header: true,
                        child: Text(
                          'Listen to your books',
                          style: t.textTheme.headlineSmall,
                          textAlign: TextAlign.center,
                        ),
                      ),
                      const SizedBox(height: Space.s10),
                      FilledButton.icon(
                        key: const Key('start-pair'),
                        icon: const Icon(Icons.computer_rounded),
                        label: const Text('Pair with your computer'),
                        onPressed: () => openPairScreen(context),
                      ),
                      about(
                        "Your library in Kotoba's own voices. Reads PDF, "
                        'Word and other files too.',
                      ),
                      const SizedBox(height: Space.s10),
                      ValueListenableBuilder(
                        valueListenable: deps.downloads.local.importing,
                        builder: (context, now, _) => now != null
                            ? ImportingBook(now)
                            : OutlinedButton.icon(
                                key: const Key('start-add'),
                                icon: const Icon(Icons.add_rounded),
                                label: const Text('Add a book'),
                                onPressed: () => unawaited(_add(deps)),
                              ),
                      ),
                      about(
                        "An EPUB or PDF from this phone, read by Android's "
                        'own voice. Needs no computer, and you can pair later.',
                      ),
                    ],
                  ),
                ),
              ),
            ),
          ),
        ),
      ),
    );
  }

  Future<void> _add(Deps deps) async {
    final said = await pickBooks(deps.uploads, deps.downloads.local);
    // This screen may be gone by now: there is a book.
    if (said != null) showAppMessage(said);
  }
}

void openPairScreen(BuildContext context) => unawaited(
  Navigator.of(
    context,
  ).push(MaterialPageRoute<void>(builder: (_) => const PairScreen())),
);

/// A book being read into the phone.
class ImportingBook extends StatelessWidget {
  const ImportingBook(this.now, {super.key});
  final Importing now;

  @override
  Widget build(BuildContext context) => Column(
    key: const Key('importing-book'),
    mainAxisSize: MainAxisSize.min,
    crossAxisAlignment: CrossAxisAlignment.start,
    children: [
      Text(
        'Adding ${now.name}…',
        maxLines: 1,
        overflow: TextOverflow.ellipsis,
        style: Theme.of(context).textTheme.bodyMedium,
      ),
      const SizedBox(height: Space.s4),
      ProgressLine(
        value: now.progress == 0 ? null : now.progress,
        size: ProgressSize.task,
        label: 'Adding the book',
      ),
    ],
  );
}
