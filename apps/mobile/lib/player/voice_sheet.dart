import 'dart:async';

import 'package:flutter/material.dart';

import '../deps.dart';
import '../logic/prepare_estimate.dart';
import '../phone_speaker.dart';
import '../protocol/models.dart';
import 'phone_voice_screen.dart';
import '../state/chunk_downloader.dart';
import '../state/local_books.dart';
import '../state/phone_voices.dart';
import '../state/voice_choices.dart';
import '../widgets/phone_voice_tile.dart';
import '../widgets/voice_tile.dart';
import 'player_controller.dart';
import 'player_host.dart';
import 'voice_sample_player.dart';
import '../ui/ui.dart';
import '../theme/tokens.dart';

/// The region of an Android voice's label ("English (United Kingdom)" ->
/// "United Kingdom"), else the whole label.
String androidVoiceRegion(String label) =>
    RegExp(r'\(([^)]+)\)').firstMatch(label)?.group(1)?.trim() ?? label;

/// The book's language, as far as the phone knows.
String? bookLanguage(Deps deps, PlayerController c) =>
    c.knownDoc?.language ??
    deps.downloads.texts.doc(c.download.docId)?.language;

/// Opens the book again in another voice, in place of the player's page
/// (`reopenPlayer`, handed over by the page: this sheet doesn't know it).
typedef ReopenPlayer =
    Future<void> Function(
      NavigatorState nav,
      Route<dynamic> route,
      PlayerHost host,
      PlayerController c,
    );

/// "Voice" in the player. Made for a phone without its computer: what plays
/// right now comes first, what the computer has to make is folded away and
/// can be asked for ahead of time.
Future<void> showVoiceSheet(
  BuildContext context,
  PlayerController c, {
  required ReopenPlayer reopen,
}) {
  final route = ModalRoute.of(context)!;
  return showSheet<void>(
    context,
    maxHeightFactor: 0.85,
    builder: (ctx) => VoiceSheet(
      controller: c,
      deps: Deps.of(context),
      playerRoute: route,
      reopen: reopen,
    ),
  );
}

class VoiceSheet extends StatefulWidget {
  const VoiceSheet({
    super.key,
    required this.controller,
    required this.deps,
    required this.playerRoute,
    required this.reopen,
  });
  final PlayerController controller;
  final Deps deps;

  /// The player screen under the sheet, replaced when the book is reopened.
  final Route<dynamic> playerRoute;
  final ReopenPlayer reopen;

  @override
  State<VoiceSheet> createState() => _VoiceSheetState();
}

class _VoiceSheetState extends State<VoiceSheet> {
  late final _samples = VoiceSamplePlayer(backend: phoneVoiceSampleBackend);
  PlayerController get c => widget.controller;
  Deps get deps => widget.deps;
  PlayerHost get _host => deps.player!;
  VoiceChoices get _choices => _host.voiceChoices!;
  PhoneVoices? get _voices => _host.phoneVoices;
  String get _docId => c.download.docId;

  /// The phone's own book: the computer has no voices for it.
  bool get _own => LocalBooks.owns(_docId);
  BookDownloader? get _book => deps.downloads.books[_docId];

  /// Null while the phone doesn't know it: then every voice is listed.
  late String? _language = bookLanguage(deps, c);

  /// The audiobook added to this book on the computer, if any.
  late String? _recording =
      c.knownDoc?.recordingVoiceId ??
      deps.downloads.texts.doc(c.download.docId)?.recordingVoiceId;

  ({String key, String amount})? _saved;
  bool _savedRead = false;
  bool _showAll = false;
  bool _busy = false;

  /// A few Android voices at first: some phones have dozens.
  static const _few = 4;

  @override
  void initState() {
    super.initState();
    unawaited(_readSaved());
    unawaited(_voices?.load());
    unawaited(_choices.refresh());
    unawaited(_askBook());
  }

  /// A book the player knows no details of (opened from a download, before
  /// its text is saved): the computer says which language it is in, so the
  /// list holds only the voices that can read it. And whether it has an
  /// audiobook, which can have been added or removed since.
  Future<void> _askBook() async {
    final api = deps.app.api;
    if (_own || api == null || !deps.app.isConnected) return;
    try {
      final doc = await api.getDoc(_docId);
      if (!mounted) return;
      setState(() {
        _recording = doc.recordingVoiceId;
        if (doc.language?.isNotEmpty ?? false) _language ??= doc.language;
      });
    } catch (_) {} // listed unfiltered, as before
  }

  @override
  void dispose() {
    _samples.dispose();
    super.dispose();
  }

  Future<void> _readSaved() async {
    final store = _host.chunkStore;
    final m = await store?.manifest(_docId);
    final amount = await store?.savedAmount(_docId);
    if (!mounted) return;
    setState(() {
      _savedRead = true;
      _saved = m == null || amount == null
          ? null
          : (
              key: voiceKey(m.engineId, m.voiceId),
              amount: amount.whole ? 'Whole book' : _hours(amount.seconds),
            );
    });
  }

  static String _hours(double seconds) {
    final min = (seconds / 60).round();
    if (min < 1) return 'Less than a minute';
    final h = min ~/ 60, m = min % 60;
    return [if (h > 0) '$h h', if (m > 0 || h == 0) '$m min'].join(' ');
  }

  // ---- choosing ------------------------------------------------------------

  Future<void> _useSaved() async {
    await _choices.cancel(_docId);
    if (c.preparedVoice?.call() != _saved!.key) {
      // It plays the voice that is still coming in: the computer has to go
      // back to this one, else it would open in that again.
      final at = _saved!.key.indexOf('/');
      return _ask(
        VoiceRequest(
          docId: _docId,
          engineId: _saved!.key.substring(0, at),
          voiceId: _saved!.key.substring(at + 1),
          name: _choices.nameOf(_saved!.key),
        ),
        reopen: true,
      );
    }
    await _usePrepared();
  }

  Future<void> _usePrepared() async {
    await _voices?.choose(_docId, phone: false);
    if (c.phoneVoice.inUse) await c.switchVoice(phone: false);
    if (mounted) Navigator.of(context).pop();
  }

  Future<void> _useAndroid(AndroidVoice v) async {
    final voices = _voices!;
    final same = c.phoneVoice.inUse && voices.voiceFor(_language)?.id == v.id;
    await voices.setVoice(_language, v.id);
    await voices.choose(_docId, phone: true);
    if (!same) await c.switchVoice(phone: true);
    if (mounted) Navigator.of(context).pop();
  }

  Future<void> _useComputer(ComputerVoice v) async {
    if (v.key == c.preparedVoice?.call() && deps.app.isConnected) {
      await _choices.cancel(_docId);
      return _usePrepared();
    }
    await _ask(
      VoiceRequest(
        docId: _docId,
        engineId: v.model.id,
        voiceId: v.voice.id,
        name: _choices.nameOf(v.key),
      ),
      // Audio on the phone plays on until the new voice is complete.
      // Without any, the computer's is all there is.
      reopen: _saved == null,
    );
  }

  Future<void> _ask(VoiceRequest r, {required bool reopen}) async {
    if (_busy) return;
    setState(() => _busy = true);
    final told = await _choices.request(r);
    if (told && reopen) {
      await _voices?.choose(_docId, phone: false);
      if (!mounted) return;
      final nav = Navigator.of(context);
      nav.pop();
      await widget.reopen(nav, widget.playerRoute, _host, c);
      return;
    }
    if (mounted) setState(() => _busy = false);
  }

  // ---- the list --------------------------------------------------------------

  @override
  Widget build(BuildContext context) => ListenableBuilder(
    listenable: Listenable.merge([
      _choices,
      deps.app,
      deps.downloads,
      c,
      ?_voices,
    ]),
    builder: (context, _) => ListView(
      shrinkWrap: true,
      padding: const EdgeInsets.only(bottom: Space.s7),
      children: [
        Padding(
          padding: const EdgeInsets.fromLTRB(Space.s9, 0, Space.s9, Space.s4),
          child: Text('Voice', style: Theme.of(context).textTheme.titleLarge),
        ),
        ..._news(),
        ..._streaming(),
        _head('Ready on this phone'),
        if (_savedRead) ..._ready(),
        if (!_own) ...[const SizedBox(height: Space.s4), _computer()],
      ],
    ),
  );

  Widget _head(String text) => Padding(
    padding: const EdgeInsets.fromLTRB(Space.s9, Space.s4, Space.s9, Space.s2),
    child: Text(
      text,
      style: Theme.of(context).textTheme.labelLarge?.copyWith(
        color: Theme.of(context).colorScheme.onSurfaceVariant,
      ),
    ),
  );

  Widget _note(String text, {Key? key}) => Padding(
    key: key,
    padding: const EdgeInsets.fromLTRB(Space.s9, Space.s4, Space.s9, Space.s4),
    child: Text(
      text,
      style: Theme.of(context).textTheme.bodyMedium?.copyWith(
        color: Theme.of(context).colorScheme.onSurfaceVariant,
      ),
    ),
  );

  /// The voice on its way, when there is one.
  List<Widget> _news() {
    final r = _choices.requestFor(_docId);
    if (r != null) {
      return [
        ListTile(
          key: const Key('voice-request'),
          contentPadding: const EdgeInsets.symmetric(horizontal: Space.s9),
          leading: const Icon(Icons.schedule_rounded),
          title: Text(r.name),
          subtitle: const Text(
            'Will be prepared when your computer is in reach',
          ),
          trailing: TextButton(
            key: const Key('voice-request-cancel'),
            onPressed: () => unawaited(_choices.cancel(_docId)),
            child: const Text('Cancel'),
          ),
        ),
      ];
    }
    final refused = _choices.refusedFor(_docId);
    if (refused != null) {
      return [
        _note(
          "Your computer can't read this book with $refused any more. "
          'Choose another voice.',
          key: const Key('voice-refused'),
        ),
      ];
    }
    final b = _book, next = b?.newVoice;
    if (b == null || next == null || b.newVoiceReady || !b.replacingVoice) {
      return const [];
    }
    final done = (b.progress.fraction * 100).floor();
    return [
      ListTile(
        key: const Key('voice-coming'),
        contentPadding: const EdgeInsets.symmetric(horizontal: Space.s9),
        leading: const Icon(Icons.downloading_rounded),
        title: Text(_choices.nameOf(next)),
        subtitle: Text(
          b.replacementFailed
              ? "Your computer couldn't make some parts. The voice you have "
                    'stays.'
              : '$done% on this phone. The voice you have stays until it is '
                    'complete.',
        ),
      ),
    ];
  }

  /// The computer's voice playing now, when nothing below would show it:
  /// streamed, not saved here, so it is neither "ready on this phone" nor in
  /// the folded list (where it would be out of sight).
  List<Widget> _streaming() {
    final playing = c.phoneVoice.inUse ? null : c.preparedVoice?.call();
    final b = _book;
    if (playing == null ||
        !_savedRead ||
        playing == _saved?.key ||
        (b != null && b.newVoiceReady && b.newVoice == playing)) {
      return const [];
    }
    return [
      _head('Playing now'),
      _prepared(
        playing,
        'From your computer',
        selected: true,
        onSelect: () async => Navigator.of(context).pop(),
      ),
      const SizedBox(height: Space.s4),
    ];
  }

  List<Widget> _ready() {
    final saved = _saved, b = _book;
    final voices = _voices;
    final playing = c.phoneVoice.inUse ? null : c.preparedVoice?.call();
    return [
      if (b != null && b.newVoiceReady && b.replacingVoice)
        _prepared(
          b.newVoice!,
          'Whole book',
          selected: playing == b.newVoice,
          onSelect: () async {
            await _voices?.choose(_docId, phone: false);
            if (!mounted) return;
            final nav = Navigator.of(context);
            nav.pop();
            await widget.reopen(nav, widget.playerRoute, _host, c);
          },
        ),
      if (saved != null)
        _prepared(
          saved.key,
          saved.amount,
          selected: playing == saved.key,
          onSelect: _useSaved,
        ),
      if (voices != null) ..._android(voices),
    ];
  }

  Widget _prepared(
    String key,
    String amount, {
    required bool selected,
    required Future<void> Function() onSelect,
  }) => VoiceTile(
    key: Key('voice-saved-$key'),
    id: 'voice-saved-$key',
    name: _choices.nameOf(key),
    subtitle: amount,
    samples: _samples,
    sampleKey: key,
    sample: _choices.canSample(key) ? () => _choices.sample(key) : null,
    selected: selected,
    onSelect: _busy ? null : () => unawaited(onSelect()),
  );

  List<Widget> _android(PhoneVoices voices) {
    if (voices.mode == PhoneVoiceMode.off && !_own) {
      return [
        ListTile(
          key: const Key('voice-android-off'),
          contentPadding: const EdgeInsets.symmetric(horizontal: Space.s9),
          title: const Text('Phone voice'),
          subtitle: const Text('Turned off in Settings'),
          trailing: const Icon(Icons.chevron_right_rounded),
          onTap: () => unawaited(
            Navigator.of(context).push(
              MaterialPageRoute<void>(
                builder: (_) => PhoneVoiceScreen(
                  voices: voices,
                  texts: deps.downloads.texts,
                ),
              ),
            ),
          ),
        ),
      ];
    }
    if (voices.found == null) return const [];
    final problem = voices.problemFor(_language);
    if (problem != null) {
      return [
        _note(problem.message(_language), key: const Key('voice-android-none')),
        PhoneVoiceSettingsTile(voices: voices),
      ];
    }
    if (c.readAlong?.index == null && !deps.app.isConnected) {
      return [
        _note(
          "The phone's own voice needs the text of this book. It is saved "
          'the next time your computer is in reach.',
          key: const Key('voice-no-text'),
        ),
      ];
    }
    final all = _choices.favouritesFirst(
      voices.voicesFor(_language),
      (v) => androidVoiceKey(v.id),
    );
    final now = voices.voiceFor(_language);
    final shown = _showAll || all.length <= _few + 1
        ? all
        : [
            ...all.take(_few),
            if (now != null && !all.take(_few).contains(now)) now,
          ];
    return [
      for (final v in shown)
        PhoneVoiceTile(
          voice: v,
          voices: voices,
          samples: _samples,
          name: _androidName(voices, v),
          subtitle: 'Phone voice',
          selected: c.phoneVoice.inUse && v.id == now?.id,
          onSelect: () => unawaited(_useAndroid(v)),
          favourite: _choices.isFavourite(androidVoiceKey(v.id)),
          onFavourite: () =>
              unawaited(_choices.toggleFavourite(androidVoiceKey(v.id))),
        ),
      if (shown.length < all.length)
        ListTile(
          key: const Key('voice-android-all'),
          contentPadding: const EdgeInsets.only(left: 76, right: Space.s9),
          title: Text('Show all ${all.length} phone voices'),
          onTap: () => setState(() => _showAll = true),
        ),
    ];
  }

  /// Android names no voice: "United Kingdom 2" says at least where it is
  /// from (the list is the book's language already), numbered in the order
  /// Android gives them when a region has several.
  String _androidName(PhoneVoices voices, AndroidVoice v) {
    final region = androidVoiceRegion(v.label);
    final same = [
      for (final o in voices.voicesFor(_language))
        if (androidVoiceRegion(o.label) == region) o,
    ];
    return same.length < 2 ? region : '$region ${same.indexOf(v) + 1}';
  }

  Widget _computer() {
    final connected = deps.app.isConnected;
    final playing = c.phoneVoice.inUse ? null : c.preparedVoice?.call();
    final b = _book;
    final coming = b != null && b.replacingVoice ? b.newVoice : null;
    final recording = _recording;
    final listed =
        [
          if (recording != null)
            (
              model: const VoiceModel(
                id: recordingEngine,
                displayName: 'The audiobook added to this book',
                state: 'ready',
              ),
              voice: EngineVoice(id: recording, name: 'Human narrator'),
            ),
          ..._choices.voicesFor(_language),
        ]
        // Listed above, unless the computer has moved on from it.
        .where(
          (v) => v.key != coming && (v.key != _saved?.key || coming != null),
        );
    final all = _choices.favouritesFirst(
      // The book's audiobook before any, then the user's own mixes and voices next: at the end of a model's
      // voices they were out of sight.
      [
        ...listed.where((v) => v.model.id == recordingEngine),
        ...listed.where((v) => v.voice.isOwn),
        ...listed.where((v) => !v.voice.isOwn && v.model.id != recordingEngine),
      ],
      (v) => v.key,
    );
    final made = all.where((v) => v.model.id != recordingEngine);
    final models = {for (final v in made) v.model.id};
    final languages = {for (final v in made) primaryLanguage(v.voice.language)};
    return ExpansionTile(
      key: const Key('voice-computer'),
      tilePadding: const EdgeInsets.symmetric(horizontal: Space.s9),
      shape: const Border(),
      title: const Text('Needs your computer'),
      subtitle: Text(
        all.isEmpty
            ? 'No voices known yet'
            : connected
            ? 'Your computer prepares the book in the voice you choose'
            : 'Choose one now, to be prepared when your computer is in reach',
      ),
      children: [
        if (all.isEmpty)
          _note(
            connected
                ? 'Turn on a voice in Kotoba on your computer.'
                : 'The voices show up here after connecting to your computer.',
          ),
        for (final v in all)
          VoiceTile(
            key: Key('voice-${v.key}'),
            id: 'voice-${v.key}',
            name: _choices.nameOf(v.key),
            subtitle: _computerSubtitle(
              v,
              model: models.length > 1,
              language: languages.length > 1,
            ),
            samples: _samples,
            sampleKey: v.key,
            sample: _choices.canSample(v.key)
                ? () => _choices.sample(v.key)
                : null,
            selected:
                v.key == _choices.requestFor(_docId)?.key ||
                _saved == null && v.key == playing,
            onSelect: _busy ? null : () => unawaited(_useComputer(v)),
            favourite: _choices.isFavourite(v.key),
            onFavourite: () => unawaited(_choices.toggleFavourite(v.key)),
          ),
      ],
    );
  }
}

/// What tells a computer voice apart in the list: its model and its
/// language when the list holds several, else its description.
String? _computerSubtitle(
  ComputerVoice v, {
  required bool model,
  required bool language,
}) {
  if (v.model.id == recordingEngine) return v.model.displayName;
  final parts = [
    if (model) v.model.displayName,
    if (language) v.voice.languageLabel ?? languageName(v.voice.language),
    if (v.voice.isOwn) 'Your voice',
  ];
  return parts.isEmpty ? v.voice.description : parts.join(' · ');
}

/// Who reads the book, at the top of the player; opens the [VoiceSheet].
class VoiceButton extends StatelessWidget {
  const VoiceButton({
    super.key,
    required this.controller,
    required this.reopen,
  });
  final PlayerController controller;
  final ReopenPlayer reopen;

  @override
  Widget build(BuildContext context) {
    final c = controller;
    final deps = Deps.maybeOf(context);
    final choices = deps?.player?.voiceChoices;
    final key = c.preparedVoice?.call();
    final label = c.phoneVoice.inUse
        ? 'Phone voice'
        : key == null
        ? 'Voice'
        : choices?.nameOf(key) ?? 'Voice';
    if (choices == null && !c.phoneVoice.inUse) return const SizedBox.shrink();
    return TextButton(
      key: const Key('voice'),
      onPressed: choices == null
          ? null
          : () => unawaited(showVoiceSheet(context, c, reopen: reopen)),
      child: Semantics(
        label: 'Voice: $label',
        excludeSemantics: true,
        child: Row(
          mainAxisSize: MainAxisSize.min,
          children: [
            const Icon(Icons.record_voice_over_outlined, size: 18),
            const SizedBox(width: Space.s4),
            Flexible(child: Text(label, overflow: TextOverflow.ellipsis)),
          ],
        ),
      ),
    );
  }
}
