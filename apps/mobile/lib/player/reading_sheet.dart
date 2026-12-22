import 'package:flutter/material.dart';

import '../state/reading_settings.dart';

const themeNames = {
  ThemeMode.system: 'System',
  ThemeMode.light: 'Light',
  ThemeMode.dark: 'Dark',
};

/// The "Aa" sheet: how the read-along text looks. Every change applies at
/// once; the text stays in view (not dimmed) above the sheet.
void showReadingSheet(BuildContext context, ReadingPrefs prefs) {
  showModalBottomSheet<void>(
    context: context,
    isScrollControlled: true,
    barrierColor: Colors.transparent,
    constraints: BoxConstraints(
      maxWidth: 640,
      maxHeight: MediaQuery.sizeOf(context).height * 0.5,
    ),
    builder: (_) => ReadingSheet(prefs: prefs),
  );
}

class ReadingSheet extends StatelessWidget {
  const ReadingSheet({super.key, required this.prefs});
  final ReadingPrefs prefs;

  @override
  Widget build(BuildContext context) {
    final tt = Theme.of(context).textTheme;
    return ListenableBuilder(
      listenable: prefs,
      builder: (context, _) {
        final r = prefs.reading;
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

class _Choice<T extends Enum> extends StatelessWidget {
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
              key: Key('$label-${e.key.name}'),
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
