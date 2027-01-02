import 'dart:async';
import 'dart:io';

import 'package:flutter/material.dart';

import '../protocol/friendly_error.dart';
import '../protocol/kotoba_api.dart';
import '../protocol/learning.dart';
import '../theme/tokens.dart';
import '../ui/ui.dart';
import '../widgets/dictionary_offer.dart';
import 'voice_sample_player.dart';

/// A tapped word: what it means, hearing it, saving it with its sentence.
class TappedWord {
  const TappedWord({
    required this.language,
    required this.docId,
    required this.sentenceId,
    required this.sentence,
    required this.surface,
    required this.token,
    this.translation,
    this.translationLanguage,
    this.machine = false,
    this.translatedBefore = '',
    this.translatedAfter = '',
    this.examples = const [],
    this.before = '',
    this.after = '',
  });

  /// What stands around it in the sentence: which of several words written
  /// the same it is, and whether it is a name.
  final String before, after;
  final String language, docId, sentenceId, sentence, surface;
  final WordToken token;
  final String? translation, translationLanguage;

  /// [translation] is a machine's.
  final bool machine;

  /// What stands around the word in all that [translation] translates.
  final String translatedBefore, translatedAfter;

  /// Other sentences of the chapter with it, and their translations.
  final List<(String, String?)> examples;
}

Future<void> showWordSheet(
  BuildContext context, {
  required KotobaApi api,
  required TappedWord word,
  required VoidCallback onReadFromHere,
  VoidCallback? onDictionary,
}) => showSheet<void>(
  context,
  maxHeightFactor: 0.7,
  maxWidth: 640,
  builder: (_) => WordSheet(
    api: api,
    word: word,
    onReadFromHere: onReadFromHere,
    onDictionary: onDictionary,
  ),
);

/// A word's audio in the cache folder, made by the computer the first time.
Future<File> spokenFile(
  KotobaApi api,
  String language,
  String text, {
  String? docId,
}) async {
  final file = await VoiceSamplePlayer.tempFile('$language-${text.hashCode}');
  final bytes = await api.say(language, text, docId: docId);
  return file.writeAsBytes(bytes);
}

class WordSheet extends StatefulWidget {
  const WordSheet({
    super.key,
    required this.api,
    required this.word,
    required this.onReadFromHere,
    this.onDictionary,
  });
  final KotobaApi api;
  final TappedWord word;
  final VoidCallback onReadFromHere;

  /// The language has a dictionary now.
  final VoidCallback? onDictionary;

  @override
  State<WordSheet> createState() => _WordSheetState();
}

class _WordSheetState extends State<WordSheet> {
  final _voice = VoiceSamplePlayer();
  WordLookup? _found;
  String? _error;
  SaidHere? _here;
  bool _finding = false;

  /// As shown: the meaning of this sentence on top.
  List<DictionaryEntry> _entries = const [];
  bool _saved = false, _known = false, _busy = false;

  /// The word itself in the dictionary, not one of its parts.
  DictionaryEntry? get _own =>
      (_found?.entries.isNotEmpty ?? false) ? _entries.firstOrNull : null;

  TappedWord get w => widget.word;

  @override
  void initState() {
    super.initState();
    unawaited(_load());
  }

  @override
  void dispose() {
    _voice.dispose();
    super.dispose();
  }

  Future<void> _load() async {
    try {
      final f = await widget.api.lookUp(
        w.language,
        w.surface,
        w.token.lemma,
        reading: w.token.reading,
        before: w.before,
        after: w.after,
      );
      if (!mounted) return;
      setState(() {
        _found = f;
        _entries = f.entries.isNotEmpty ? f.entries : f.parts;
        _saved = f.saved?.saved ?? false;
        _known = f.saved?.known ?? false;
      });
      unawaited(_findHere(f));
    } catch (e) {
      if (mounted) setState(() => _error = requestErrorText(e));
    }
  }

  /// The word of the translation that says it; the sheet does without when
  /// the computer cannot tell (an older version, out of reach).
  Future<void> _findHere(WordLookup f) async {
    final text = w.translation, into = w.translationLanguage;
    if (text == null || into == null) return;
    setState(() => _finding = true);
    SaidHere? here;
    try {
      here = await widget.api.findInTranslation(
        before: w.translatedBefore,
        word: w.surface,
        after: w.translatedAfter,
        language: w.language,
        translation: text,
        translationLanguage: into,
        meanings: [for (final e in f.entries) ...e.meanings],
        meaningsLanguage: f.dictionaryLanguage ?? into,
      );
    } catch (_) {}
    if (!mounted) return;
    setState(() {
      _finding = false;
      _here = here;
      _entries = DictionaryEntry.hereFirst(_entries, here?.meaning);
    });
  }

  Future<void> _change(Map<String, Object?> body, VoidCallback then) async {
    setState(() {
      _busy = true;
      _error = null;
    });
    try {
      await widget.api.putWord(w.language, w.token.lemma, body);
      if (mounted) setState(then);
    } catch (e) {
      if (mounted) setState(() => _error = requestErrorText(e));
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  void _save() => _saved
      ? _change({'saved': false}, () => _saved = false)
      : _change({
          'saved': true,
          if (_found?.saved == null) 'status': _known ? 'known' : 'learning',
          'surface': w.surface,
          'reading': _own?.reading ?? w.token.reading,
          'definition': _found?.short(_entries),
          'document_id': w.docId,
          'sentence_id': w.sentenceId,
          'sentence': w.sentence,
          'reference': w.translation,
        }, () => _saved = true);

  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context);
    final muted = _quiet(context);
    final f = _found;
    final first = _own;
    // The base form's, not that of the form in the text.
    final reading = first?.reading ?? w.token.reading;
    final mark = f?.mark ?? w.token.mark;
    final form = f?.form ?? first?.form;
    final also = [
      for (final a in first?.also ?? const <String>[])
        if (a != w.token.lemma && a != w.surface) a,
    ];
    final said = [
      for (final s in first?.senses ?? const <Sense>[]) ?s.example,
    ].toSet().take(2);
    return Padding(
      key: const Key('word-sheet'),
      padding: const EdgeInsets.fromLTRB(Space.s9, 0, Space.s9, Space.s7),
      child: Column(
        mainAxisSize: MainAxisSize.min,
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Row(
            children: [
              Expanded(
                child: Text.rich(
                  TextSpan(
                    text: w.token.lemma,
                    style: t.textTheme.headlineSmall,
                    children: [
                      if (reading != null && reading != w.token.lemma)
                        TextSpan(text: '  $reading', style: muted),
                      if (first?.ipa case final ipa?)
                        TextSpan(text: '  $ipa', style: muted),
                      if (mark != null)
                        TextSpan(
                          text: mark == 'name' ? '  name' : '  $mark',
                          style: t.textTheme.labelLarge?.copyWith(
                            color: wordMarkColor(context, mark),
                          ),
                        ),
                    ],
                  ),
                ),
              ),
              ListenableBuilder(
                listenable: _voice,
                builder: (_, _) => IconButton(
                  key: const Key('word-hear'),
                  tooltip: _voice.failed == null
                      ? 'Hear the word'
                      : 'No voice could read it',
                  icon: Icon(
                    _voice.failed == null
                        ? Icons.volume_up_rounded
                        : Icons.volume_off_rounded,
                  ),
                  onPressed: () => _voice.toggle(
                    'word',
                    () => spokenFile(
                      widget.api,
                      w.language,
                      w.surface,
                      docId: w.docId,
                    ),
                  ),
                ),
              ),
              IconButton(
                key: const Key('word-save'),
                tooltip: _saved ? 'Take off the word list' : 'Save the word',
                isSelected: _saved,
                icon: const Icon(Icons.bookmark_border_rounded),
                selectedIcon: const Icon(Icons.bookmark_rounded),
                onPressed: f == null || _busy ? null : _save,
              ),
            ],
          ),
          if (form != null ||
              w.surface.toLowerCase() != w.token.lemma.toLowerCase())
            Text(['In the text: ${w.surface}', ?form].join(', '), style: muted),
          if (also.isNotEmpty)
            Text('Also written ${also.join('、')}', style: muted),
          const SizedBox(height: Space.s4),
          if (_error case final e?)
            Text(
              e,
              style: t.textTheme.bodyMedium?.copyWith(
                color: t.colorScheme.error,
              ),
            )
          else if (f == null)
            const ProgressLine(value: null),
          Flexible(
            child: SingleChildScrollView(
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.stretch,
                children: [
                  if (f != null && !f.dictionaryInstalled)
                    DictionaryOffer(
                      atOnce: true,
                      language: w.language,
                      api: () => widget.api,
                      // Now it can say what the word means.
                      onInstalled: () {
                        widget.onDictionary?.call();
                        unawaited(_load());
                      },
                      fallback: Text(
                        'There is no dictionary for this language yet.',
                        style: muted,
                      ),
                    )
                  else if (f != null && _entries.isEmpty)
                    Text('Not in the dictionary.', style: muted),
                  if (f != null && f.phrases.isNotEmpty) ...[
                    const _Heading('Here it is part of'),
                    for (final e in f.phrases) ...[
                      Text(
                        [e.word, ?e.reading].join(' · '),
                        style: t.textTheme.titleMedium,
                      ),
                      Text(e.brief.join(', '), style: t.textTheme.bodyLarge),
                    ],
                  ],
                  if (_entries.isNotEmpty) ...[
                    if (first == null)
                      const _Heading(
                        'Not in the dictionary as one word. Its parts:',
                      ),
                    _Meanings(
                      _entries,
                      shown: first == null
                          ? _entries
                          : DictionaryEntry.worthALine(_entries, w.surface),
                      lemma: w.token.lemma,
                      here: _here?.meaning != null,
                    ),
                  ],
                  if (w.translation case final text?)
                    _InSentence(
                      translation: text,
                      machine: w.machine,
                      here: _here,
                      finding: _finding,
                      explained: _own != null,
                    ),
                  if (f != null && f.characters.isNotEmpty) ...[
                    _Heading(w.language == 'ja' ? 'Kanji' : 'Characters'),
                    for (final ch in f.characters)
                      Text.rich(
                        TextSpan(
                          text: ch.char,
                          style: t.textTheme.titleLarge,
                          children: [
                            TextSpan(
                              text: '  ${ch.meanings.join(', ')}',
                              style: t.textTheme.bodyLarge,
                            ),
                            TextSpan(
                              text: '  ${ch.sounds.join('、')}',
                              style: muted,
                            ),
                          ],
                        ),
                      ),
                  ],
                  if (said.isNotEmpty) ...[
                    const _Heading('Examples'),
                    for (final (text, means) in said) _Example(text, means),
                  ],
                  if (w.examples.isNotEmpty) ...[
                    const _Heading('Also in this chapter'),
                    for (final (text, means) in w.examples)
                      _Example(text, means),
                  ],
                ],
              ),
            ),
          ),
          const SizedBox(height: Space.s4),
          Wrap(
            alignment: WrapAlignment.spaceBetween,
            crossAxisAlignment: WrapCrossAlignment.center,
            children: [
              FilterChip(
                key: const Key('word-known'),
                label: const Text('I know this word'),
                selected: _known,
                onSelected: f == null || _busy
                    ? null
                    : (v) => _change({
                        'status': v ? 'known' : 'learning',
                      }, () => _known = v),
              ),
              FilledButton.tonalIcon(
                key: const Key('word-read-from-here'),
                onPressed: () {
                  Navigator.pop(context);
                  widget.onReadFromHere();
                },
                icon: const Icon(Icons.play_arrow_rounded),
                label: const Text('Read from here'),
              ),
            ],
          ),
        ],
      ),
    );
  }
}

/// The colour of a Japanese word's level or of a name, as on the desktop.
Color wordMarkColor(BuildContext context, String mark) {
  final light = Theme.of(context).brightness == Brightness.light;
  return switch (mark) {
    'N5' => light ? LightTokens.level1 : DarkTokens.level1,
    'N4' => light ? LightTokens.level2 : DarkTokens.level2,
    'N3' => light ? LightTokens.level3 : DarkTokens.level3,
    'N2' => light ? LightTokens.level4 : DarkTokens.level4,
    'N1' => light ? LightTokens.level5 : DarkTokens.level5,
    _ => light ? LightTokens.wordName : DarkTokens.wordName,
  };
}

TextStyle? _quiet(BuildContext context) {
  final t = Theme.of(context);
  return t.textTheme.bodyMedium?.copyWith(
    color: t.colorScheme.onSurfaceVariant,
  );
}

class _Heading extends StatelessWidget {
  const _Heading(this.text);
  final String text;

  @override
  Widget build(BuildContext context) => Padding(
    padding: const EdgeInsets.only(top: Space.s6, bottom: Space.s1),
    child: SectionTitle(text, small: true, maxLines: 2),
  );
}

/// The sentence's translation, with the word that says it. [explained]: what
/// the word means is said already, by the dictionary.
class _InSentence extends StatefulWidget {
  const _InSentence({
    required this.translation,
    required this.machine,
    required this.here,
    required this.finding,
    required this.explained,
  });
  final String translation;
  final bool machine, finding, explained;
  final SaidHere? here;

  @override
  State<_InSentence> createState() => _InSentenceState();
}

class _InSentenceState extends State<_InSentence> {
  /// A translation can be of a whole paragraph.
  static const _long = 220;
  bool _whole = false;

  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context), muted = _quiet(context), h = widget.here;
    final _InSentence(:translation, :machine, :finding, :explained) = widget;
    final (before, after) = clipAround(
      h?.before ?? '',
      h?.after ?? translation,
      _whole ? null : _long,
    );
    // Its parts go together in the direction of the translation.
    final own = ownDirection(translation) != translation;
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        const _Heading('In this sentence'),
        if (h != null && !explained)
          Text.rich(
            TextSpan(
              text: h.word,
              style: t.textTheme.titleLarge,
              children: [
                if (!h.sure) TextSpan(text: '  probably', style: muted),
              ],
            ),
          ),
        Text.rich(
          TextSpan(
            text: own ? '\u2068$before' : before,
            children: [
              if (h != null) ...[
                TextSpan(
                  text: h.word,
                  style: TextStyle(
                    color: t.colorScheme.onSurface,
                    fontWeight: FontWeight.w700,
                  ),
                ),
              ],
              TextSpan(text: own ? '$after\u2069' : after),
              if (machine) const TextSpan(text: ' (machine translation)'),
            ],
          ),
          style: muted,
        ),
        if (translation.length > _long)
          Align(
            alignment: Alignment.centerLeft,
            child: TextButton(
              onPressed: () => setState(() => _whole = !_whole),
              child: Text(_whole ? 'Less of it' : 'Whole passage'),
            ),
          ),
        if (finding) const ProgressLine(value: null),
      ],
    );
  }
}

/// A line for each word: "history, story". All of it on request.
class _Meanings extends StatefulWidget {
  const _Meanings(
    this.entries, {
    required this.shown,
    required this.lemma,
    required this.here,
  });
  final List<DictionaryEntry> entries, shown;
  final String lemma;

  /// The first meaning is the one of this sentence.
  final bool here;

  @override
  State<_Meanings> createState() => _MeaningsState();
}

class _MeaningsState extends State<_Meanings> {
  bool _all = false;

  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context), muted = _quiet(context), shown = widget.shown;
    final more =
        shown.length < widget.entries.length ||
        shown.any(
          (e) =>
              e.meanings.length > 1 ||
              e.meanings.firstOrNull != e.brief.join(', '),
        );
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        for (final (i, e) in (_all ? widget.entries : shown).indexed)
          if (_all)
            _Entry(
              e,
              lemma: widget.lemma,
              showReading: i > 0,
              here: i == 0 && widget.here,
            )
          else
            Padding(
              padding: const EdgeInsets.only(bottom: Space.s2),
              child: Text.rich(
                TextSpan(
                  children: [
                    if (e.word != widget.lemma)
                      TextSpan(
                        text: '${[e.word, ?e.reading].join(' ')}  ',
                        style: t.textTheme.titleMedium,
                      ),
                    for (final (n, b) in e.brief.indexed)
                      TextSpan(
                        text: n == 0 ? b : ', $b',
                        style: i == 0 && n == 0 && widget.here
                            ? const TextStyle(fontWeight: FontWeight.w700)
                            : null,
                      ),
                    if (e.kindText.isNotEmpty)
                      TextSpan(text: '  ${e.kindText}', style: muted),
                  ],
                ),
                style: i == 0 ? t.textTheme.titleLarge : t.textTheme.bodyLarge,
              ),
            ),
        if (more)
          Align(
            alignment: Alignment.centerLeft,
            child: TextButton(
              key: const Key('word-all-meanings'),
              onPressed: () => setState(() => _all = !_all),
              child: Text(_all ? 'Fewer meanings' : 'All meanings'),
            ),
          ),
      ],
    );
  }
}

/// A word of the dictionary with all its meanings.
class _Entry extends StatelessWidget {
  const _Entry(
    this.entry, {
    required this.lemma,
    required this.showReading,
    required this.here,
  });
  final DictionaryEntry entry;
  final String lemma;
  final bool showReading, here;

  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context), muted = _quiet(context), e = entry;
    final other = e.word != lemma;
    final head = [
      if (other) e.word,
      if (other || showReading) ?e.reading,
      if (e.kindText.isNotEmpty) e.kindText,
    ].join(' · ');
    return Padding(
      padding: const EdgeInsets.only(bottom: Space.s4),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          if (head.isNotEmpty) Text(head, style: muted),
          for (final (i, m) in e.meanings.indexed)
            Text.rich(
              TextSpan(
                text: '${i + 1}. $m',
                children: [
                  if (here && i == 0) TextSpan(text: ' · here', style: muted),
                  if (e.senses.elementAtOrNull(i)?.notes case final n?
                      when n.isNotEmpty)
                    TextSpan(text: ' · ${n.join(', ')}', style: muted),
                ],
              ),
              style: t.textTheme.bodyLarge,
            ),
        ],
      ),
    );
  }
}

class _Example extends StatelessWidget {
  const _Example(this.text, this.means);
  final String text;
  final String? means;

  @override
  Widget build(BuildContext context) => Padding(
    padding: const EdgeInsets.only(bottom: Space.s3),
    child: Text.rich(
      TextSpan(
        text: ownDirection(text),
        style: Theme.of(context).textTheme.bodyLarge,
        children: [
          if (means case final m? when m.isNotEmpty)
            TextSpan(text: '\n${ownDirection(m)}', style: _quiet(context)),
        ],
      ),
    ),
  );
}
