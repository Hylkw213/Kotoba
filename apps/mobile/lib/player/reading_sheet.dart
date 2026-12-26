import 'package:flutter/material.dart';

import '../state/reading_settings.dart';
import '../ui/ui.dart';
import 'logic/pacing.dart';

const themeNames = {
  ThemeMode.system: 'System',
  ThemeMode.light: 'Light',
  ThemeMode.dark: 'Dark',
};

/// The "Aa" sheet: how the read-along text looks. Every change applies at
/// once; the text stays in view (not dimmed) above the sheet.
void showReadingSheet(
  BuildContext context,
  ReadingPrefs prefs, {
  bool hasTranslation = false,
  bool machine = false,
  String? learning,
  bool canPace = false,
  bool noVoice = false,
}) {
  showSheet<void>(
    context,
    seeThrough: true,
    maxWidth: 640,
    maxHeightFactor: 0.5,
    safeArea: false,
    builder: (_) => ReadingSheet(
      prefs: prefs,
      hasTranslation: hasTranslation,
      machine: machine,
      learning: learning,
      canPace: canPace,
      noVoice: noVoice,
    ),
  );
}

class ReadingSheet extends StatelessWidget {
  const ReadingSheet({
    super.key,
    required this.prefs,
    this.hasTranslation = false,
    this.machine = false,
    this.learning,
    this.canPace = false,
    this.noVoice = false,
  });
  final ReadingPrefs prefs;

  /// The open book has a translation.
  final bool hasTranslation;

  /// Its language, when it is one being learned.
  final String? learning;

  /// That translation was made by a machine.
  final bool machine;

  /// Where its sentences end is known, so it can pause between them.
  final bool canPace;

  /// No voice on the computer reads the translation.
  final bool noVoice;

  @override
  Widget build(BuildContext context) {
    final tt = Theme.of(context).textTheme;
    return ListenableBuilder(
      listenable: prefs,
      builder: (context, _) {
        final r = prefs.reading;
        final isLearning = learning != null, pace = r.paceOf(learning);
        void size(int by) => prefs.reading = r.copyWith(size: r.size + by);
        return SafeArea(
          top: false,
          child: SingleChildScrollView(
            key: const Key('reading-sheet'),
            padding: const EdgeInsets.only(bottom: 16),
            child: Column(
              mainAxisSize: MainAxisSize.min,
              children: [
                _Row(
                  'Text size',
                  Row(
                    mainAxisSize: MainAxisSize.min,
                    children: [
                      IconButton(
                        key: const Key('text-smaller'),
                        tooltip: 'Smaller text',
                        icon: const Icon(Icons.remove_rounded),
                        onPressed: r.size <= ReadingSettings.sizeMin
                            ? null
                            : () => size(-ReadingSettings.sizeStep),
                      ),
                      Semantics(
                        liveRegion: true,
                        child: Text(
                          '${r.size}%',
                          key: const Key('text-size'),
                          style: tt.titleMedium,
                        ),
                      ),
                      IconButton(
                        key: const Key('text-larger'),
                        tooltip: 'Larger text',
                        icon: const Icon(Icons.add_rounded),
                        onPressed: r.size >= ReadingSettings.sizeMax
                            ? null
                            : () => size(ReadingSettings.sizeStep),
                      ),
                    ],
                  ),
                ),
                _Choice(
                  // "Line spacing" with three chips wrapped on a phone; the
                  // rows beside it don't (#295).
                  'Spacing',
                  const {
                    LineSpacing.compact: 'Compact',
                    LineSpacing.normal: 'Normal',
                    LineSpacing.open: 'Open',
                  },
                  r.spacing,
                  (v) => prefs.reading = r.copyWith(spacing: v),
                ),
                _Choice(
                  'Font',
                  const {ReadingFont.sans: 'Sans', ReadingFont.serif: 'Serif'},
                  r.font,
                  (v) => prefs.reading = r.copyWith(font: v),
                ),
                _Choice(
                  'Theme',
                  themeNames,
                  prefs.theme,
                  (v) => prefs.theme = v,
                ),
                const Divider(height: 17, indent: 24, endIndent: 24),
                SwitchListTile(
                  key: const Key('highlight-sentence'),
                  contentPadding: const EdgeInsets.symmetric(horizontal: 24),
                  title: const Text('Highlight sentence'),
                  value: r.highlightSentence,
                  onChanged: (v) =>
                      prefs.reading = r.copyWith(highlightSentence: v),
                ),
                SwitchListTile(
                  key: const Key('highlight-word'),
                  contentPadding: const EdgeInsets.symmetric(horizontal: 24),
                  title: const Text('Highlight word'),
                  value: r.highlightWord,
                  onChanged: (v) =>
                      prefs.reading = r.copyWith(highlightWord: v),
                ),
                _Choice(
                  'Strength',
                  const {
                    HighlightStrength.subtle: 'Subtle',
                    HighlightStrength.normal: 'Normal',
                    HighlightStrength.strong: 'Strong',
                  },
                  r.strength,
                  r.highlightSentence || r.highlightWord
                      ? (HighlightStrength v) =>
                            prefs.reading = r.copyWith(strength: v)
                      : null,
                ),
                if (hasTranslation || isLearning)
                  const Divider(height: 17, indent: 24, endIndent: 24),
                if (hasTranslation)
                  SwitchListTile(
                    key: const Key('show-translation'),
                    contentPadding: const EdgeInsets.symmetric(horizontal: 24),
                    title: const Text('Show the translation'),
                    subtitle: machine
                        ? const Text('Machine translation')
                        : null,
                    value: r.translation,
                    onChanged: (v) =>
                        prefs.reading = r.copyWith(translation: v),
                  ),
                if (isLearning)
                  SwitchListTile(
                    key: const Key('tap-words'),
                    contentPadding: const EdgeInsets.symmetric(horizontal: 24),
                    title: const Text('Tap a word to look it up'),
                    subtitle: Text(
                      r.tapWords
                          ? 'The first tap in a book starts reading there'
                          : 'A tap reads from that sentence',
                    ),
                    value: r.tapWords,
                    onChanged: (v) => prefs.reading = r.copyWith(tapWords: v),
                  ),
                if (isLearning && canPace) ...[
                  _Choice(
                    'Pace',
                    {for (final p in Pace.values) p: p.label},
                    pace,
                    (v) => prefs.reading = r.copyWith(
                      paces: {...r.paces, learning!: v},
                    ),
                  ),
                  Padding(
                    padding: const EdgeInsets.symmetric(horizontal: 24),
                    child: Align(
                      alignment: Alignment.centerLeft,
                      child: Text(
                        pace.hint,
                        key: const Key('pace-hint'),
                        style: tt.bodyMedium?.copyWith(
                          color: Theme.of(context).colorScheme.onSurfaceVariant,
                        ),
                      ),
                    ),
                  ),
                  _Choice(
                    'Pause after a sentence',
                    {
                      if (pace.after != null)
                        PauseAfter.off: 'With “${pace.label}”',
                      if (pace.after == null)
                        PauseAfter.off: 'Off'
                      else
                        PauseAfter.none: 'Off',
                      PauseAfter.short: 'Short',
                      PauseAfter.length: 'As long as it',
                      PauseAfter.untilPlay: 'Until Play',
                    },
                    pace.after == null && r.pauseAfter == PauseAfter.none
                        ? PauseAfter.off
                        : r.pauseAfter,
                    (v) => prefs.reading = r.copyWith(pauseAfter: v),
                  ),
                  _Choice(
                    'Say each sentence',
                    const {1: 'Once', 2: 'Twice', 3: '3 times'},
                    r.repeat,
                    (v) => prefs.reading = r.copyWith(repeat: v),
                  ),
                  if (hasTranslation)
                    SwitchListTile(
                      key: const Key('bilingual'),
                      contentPadding: const EdgeInsets.symmetric(
                        horizontal: 24,
                      ),
                      title: const Text('Read the translation out loud'),
                      subtitle: Text(
                        noVoice
                            ? 'No voice on your computer speaks its language'
                            : 'After each sentence, while connected',
                      ),
                      value: r.bilingual,
                      onChanged: (v) =>
                          prefs.reading = r.copyWith(bilingual: v),
                    ),
                ],
                const SizedBox(height: 8),
                TextButton(
                  key: const Key('reading-reset'),
                  onPressed: prefs.isDefault ? null : prefs.reset,
                  child: const Text('Reset'),
                ),
              ],
            ),
          ),
        );
      },
    );
  }
}

/// A label with its control at the other side, or below it when the text is
/// too large for one line.
class _Row extends StatelessWidget {
  const _Row(this.label, this.control);
  final String label;
  final Widget control;

  @override
  Widget build(BuildContext context) => Padding(
    padding: const EdgeInsets.symmetric(horizontal: 24, vertical: 4),
    child: SizedBox(
      width: double.infinity,
      child: Wrap(
        alignment: WrapAlignment.spaceBetween,
        crossAxisAlignment: WrapCrossAlignment.center,
        spacing: 12,
        children: [
          Text(label, style: Theme.of(context).textTheme.bodyLarge),
          control,
        ],
      ),
    ),
  );
}

class _Choice<T extends Object> extends StatelessWidget {
  const _Choice(this.label, this.options, this.value, this.onChanged);
  final String label;
  final Map<T, String> options;
  final T value;

  /// Null: switched off.
  final ValueChanged<T>? onChanged;

  @override
  Widget build(BuildContext context) => Semantics(
    container: true,
    label: label,
    explicitChildNodes: true,
    child: _Row(
      label,
      Wrap(
        spacing: 8,
        children: [
          for (final e in options.entries)
            ChoiceChip(
              key: Key(
                '$label-${switch (e.key) {
                  final Enum k => k.name,
                  final k => k,
                }}',
              ),
              label: Text(e.value),
              showCheckmark: false,
              selected: e.key == value,
              onSelected: onChanged == null ? null : (_) => onChanged!(e.key),
            ),
        ],
      ),
    ),
  );
}
