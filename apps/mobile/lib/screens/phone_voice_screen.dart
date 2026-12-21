import 'dart:async';

import 'package:flutter/material.dart';

import '../app.dart';
import '../logic/prepare_estimate.dart';
import '../player/voice_sample_player.dart';
import '../state/phone_voices.dart';
import '../protocol/models.dart';
import '../state/local_books.dart';
import '../state/text_library.dart';
import '../widgets/phone_voice_tile.dart';

/// Settings > Listening > Phone voice: when Android's own voice reads, and
/// which one for each language in the library.
class PhoneVoiceScreen extends StatefulWidget {
  const PhoneVoiceScreen({
    super.key,
    required this.voices,
    this.texts,
    this.local,
  });
  final PhoneVoices voices;
  final TextLibrary? texts;
  final LocalBooks? local;

  @override
  State<PhoneVoiceScreen> createState() => _PhoneVoiceScreenState();
}

class _PhoneVoiceScreenState extends State<PhoneVoiceScreen> {
  final _samples = VoiceSamplePlayer(backend: () => phoneVoiceSampleBackend());

  @override
  void initState() {
    super.initState();
    unawaited(widget.voices.load());
  }

  @override
  void dispose() {
    _samples.dispose();
    super.dispose();
  }

  /// The languages of the library's books, each once; the phone's own when
  /// there are no books yet.
  List<String> _languages(BuildContext context) {
    final seen = <String?>{};
    final books = [
      for (final l in [
        ...?widget.texts?.languages,
        for (final d in widget.local?.docs ?? const <DocSummary>[]) ?d.language,
      ])
        // A tag that names no language ("und") is read by any voice.
        if (widget.voices.languageOf(l) case final k?)
          if (seen.add(primaryLanguage(k))) k,
    ];
    return books.isEmpty
        ? [Localizations.localeOf(context).toLanguageTag()]
        : books;
  }

  @override
  Widget build(BuildContext context) {
    final v = widget.voices;
    final paired = Deps.maybeOf(context)?.app.isPaired ?? true;
    final t = Theme.of(context);
    Widget note(String text, {Key? key}) => Padding(
      key: key,
      padding: const EdgeInsets.fromLTRB(24, 8, 24, 8),
      child: Text(
        text,
        style: t.textTheme.bodyMedium?.copyWith(
          color: t.colorScheme.onSurfaceVariant,
        ),
      ),
    );
    Widget head(String text) => Padding(
      padding: const EdgeInsets.fromLTRB(24, 16, 24, 4),
      child: Semantics(
        header: true,
        child: Text(
          text,
          style: t.textTheme.labelLarge?.copyWith(color: t.colorScheme.primary),
        ),
      ),
    );
    return Scaffold(
      appBar: AppBar(title: const Text('Phone voice')),
      body: ListenableBuilder(
        listenable: Listenable.merge([v, ?widget.texts, ?widget.local]),
        builder: (context, _) {
          final found = v.found;
          return ListView(
            padding: const EdgeInsets.only(bottom: 32),
            children: [
              note(
                "Android's own voice reads a book on the phone itself: "
                'plainer, but it starts at once and needs no computer.',
              ),
              // Without a computer there is nothing else to read with.
              if (paired)
                RadioGroup<PhoneVoiceMode>(
                  groupValue: v.mode,
                  onChanged: (m) {
                    if (m != null) unawaited(v.setMode(m));
                  },
                  child: Column(
                    children: [
                      for (final m in PhoneVoiceMode.values)
                        RadioListTile<PhoneVoiceMode>(
                          key: Key('phone-voice-mode-${m.name}'),
                          contentPadding: const EdgeInsets.symmetric(
                            horizontal: 12,
                          ),
                          value: m,
                          title: Text(m.label),
                        ),
                    ],
                  ),
                ),
              if (!paired ||
                  v.mode != PhoneVoiceMode.off ||
                  (widget.local?.docs.isNotEmpty ?? false)) ...[
                if (found == null)
                  const Padding(
                    padding: EdgeInsets.all(32),
                    child: Center(child: CircularProgressIndicator()),
                  )
                else if (!found.hasEngine)
                  note(
                    PhoneVoiceProblem.noEngine.message(null),
                    key: const Key('phone-voice-no-engine'),
                  )
                else
                  for (final l in _languages(context)) ...[
                    head('${languageName(l)} books'),
                    if (v.voicesFor(l).isEmpty)
                      note(PhoneVoiceProblem.noVoice.message(l)),
                    for (final a in v.voicesFor(l))
                      PhoneVoiceTile(
                        voice: a,
                        voices: v,
                        samples: _samples,
                        selected: v.voiceFor(l)?.id == a.id,
                        onSelect: () => unawaited(v.setVoice(l, a.id)),
                      ),
                  ],
                PhoneVoiceSettingsTile(voices: v),
                note(
                  'Only voices that work without a connection are shown: the '
                  'others send the text of your book to a server.',
                ),
              ],
            ],
          );
        },
      ),
    );
  }
}

/// The row in Settings > Listening.
class PhoneVoiceSettingTile extends StatelessWidget {
  const PhoneVoiceSettingTile({super.key, required this.voices});
  final PhoneVoices voices;

  @override
  Widget build(BuildContext context) {
    final downloads = Deps.maybeOf(context)?.downloads;
    return ListenableBuilder(
      listenable: voices,
      builder: (context, _) => ListTile(
        key: const Key('phone-voice-setting'),
        title: const Text('Phone voice'),
        subtitle: Text(
          Deps.maybeOf(context)?.app.isPaired ?? true
              ? voices.mode.label
              : 'Voices for your books',
        ),
        trailing: const Icon(Icons.chevron_right_rounded),
        onTap: () => Navigator.of(context).push(
          MaterialPageRoute<void>(
            builder: (_) => PhoneVoiceScreen(
              voices: voices,
              texts: downloads?.texts,
              local: downloads?.local,
            ),
          ),
        ),
      ),
    );
  }
}
