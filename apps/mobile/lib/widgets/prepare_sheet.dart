import 'dart:async';
import 'dart:io';

import 'package:flutter/material.dart';
import 'package:path_provider/path_provider.dart';

import '../deps.dart';
import '../logic/download_text.dart' show wholePercent;
import '../logic/prepare_estimate.dart';
import '../player/audio_backend.dart';
import '../protocol/kotoba_api.dart';
import '../protocol/models.dart';
import '../theme/tokens.dart';
import '../ui/ui.dart';

/// What the Prepare sheet was confirmed with: how many books went to the
/// computer's queue, whether they go before the other books there, and
/// whether they should also come to this phone.
typedef PrepareChoice = ({int count, bool first, bool download});

/// The sheet's "Download to this phone" switch starts where it was left
/// last time (for as long as the app runs); on at first, since preparing
/// from the phone is mostly for listening on it.
bool prepareDownloadDefault = true;

/// Plays the voice samples; tests put a fake here.
AudioBackend Function() prepareSampleBackend = JustAudioBackend.new;

/// "Prepare on computer" for one or several books (the Library's selection
/// mode): the phone's copy of the desktop's Prepare dialog. Choose the voice
/// model and voice, seeing about how long each model takes on that
/// computer, then the books switch to that voice (when they aren't on it)
/// and join the computer's queue.
///
/// Only the models that are ready on the computer can be chosen:
/// downloading one is done there. Two switches cover what used to
/// be separate actions: Prepare first (to the front of the queue) and
/// Download to this phone (the caller starts those downloads). Returns the
/// choice, or null when the sheet was closed.
Future<PrepareChoice?> showPrepareSheet(
  BuildContext context,
  List<DocSummary> docs,
) {
  return showSheet<PrepareChoice>(
    context,
    maxHeightFactor: 0.85,
    builder: (ctx) => PrepareSheet(docs: docs, api: Deps.of(context).app.api!),
  );
}

class PrepareSheet extends StatefulWidget {
  const PrepareSheet({super.key, required this.docs, required this.api});
  final List<DocSummary> docs;
  final KotobaApi api;

  @override
  State<PrepareSheet> createState() => _PrepareSheetState();
}

class _PrepareSheetState extends State<PrepareSheet> {
  List<VoiceModel>? _models;
  Map<String, EngineInfo> _engines = const {};
  Map<String, double> _fractions = const {};
  String? _loadError;
  String? _modelId;
  String? _voiceId;
  bool _busy = false;
  String? _error;
  bool _jumpQueue = false;
  bool _download = prepareDownloadDefault;

  /// The sample playing (or loading): `engine/voice`.
  String? _playing;

  /// Whether [_playing] is still being fetched from the computer.
  bool _sampleLoading = false;

  /// The samples already saved to a temporary file by this sheet.
  final _fetched = <String>{};
  AudioBackend? _player;
  StreamSubscription<BackendState>? _playerSub;

  /// The books a voice is chosen for. One read by a person keeps that when it
  /// is prepared among others; on its own it can get another voice.
  late final List<DocSummary> _docs = () {
    final others = [
      for (final d in widget.docs)
        if (d.engineId != recordingEngine) d,
    ];
    return others.isEmpty ? widget.docs : others;
  }();
  bool get _narrated => _first.engineId == recordingEngine;
  DocSummary get _first => _docs.first;

  @override
  void initState() {
    super.initState();
    unawaited(_load());
  }

  @override
  void dispose() {
    unawaited(_playerSub?.cancel());
    final p = _player;
    if (p != null) unawaited(p.dispose());
    super.dispose();
  }

  Future<void> _load() async {
    setState(() => _loadError = null);
    try {
      final models = widget.api.listModels();
      final engines = widget.api.listEngines();
      // How much of each book is prepared in its current voice; a book the
      // computer can't say about counts as not started.
      final fractions = Future.wait([
        for (final d in widget.docs)
          widget.api
              .synthesisProgress(d.id)
              .then((p) => p.fraction, onError: (_) => 0.0),
      ]);
      final m = await models;
      final e = await engines;
      final f = await fractions;
      if (!mounted) return;
      setState(() {
        _models = [
          if (_narrated)
            VoiceModel(
              id: recordingEngine,
              displayName: 'Human narrator',
              state: 'ready',
              languages: [?_language],
            ),
          for (final x in m)
            if (!x.isUnavailable) x,
        ];
        _engines = {for (final x in e) x.id: x};
        _fractions = {
          for (var i = 0; i < widget.docs.length; i++) widget.docs[i].id: f[i],
        };
        _pickStart();
      });
    } catch (e) {
      if (!mounted) return;
      setState(
        () => _loadError = e is ApiException && e.notFound
            ? 'Update Kotoba on your computer to choose voices here.'
            : 'Could not reach your computer.',
      );
    }
  }

  /// The books' shared language; null (every voice) when they differ.
  String? get _language {
    final l = _first.language;
    if (l == null || l.isEmpty) return null;
    return _docs.every((d) => sameLanguage(d.language, l)) ? l : null;
  }

  bool _usable(VoiceModel m) =>
      m.isReady &&
      modelSpeaks(m, _engines[m.id], _language) &&
      (m.id == recordingEngine ||
          voicesFor(_engines[m.id], _language).isNotEmpty);

  /// Starts on the books' own model when it can be used, else the first
  /// one that can.
  void _pickStart() {
    final models = _models ?? const <VoiceModel>[];
    final own = models.where((m) => m.id == _first.engineId && _usable(m));
    final start = own.isNotEmpty
        ? own.first
        : models.where(_usable).firstOrNull;
    _modelId = start?.id;
    _voiceId = start == null ? null : _defaultVoice(start.id);
  }

  /// The book's own voice when it is on this model, else the model's
  /// default, else its first voice in the language.
  String? _defaultVoice(String modelId) {
    if (modelId == recordingEngine) return _first.voiceId;
    final voices = voicesFor(_engines[modelId], _language);
    if (modelId == _first.engineId &&
        voices.any((v) => v.id == _first.voiceId)) {
      return _first.voiceId;
    }
    final def = _engines[modelId]?.defaultVoice;
    if (voices.any((v) => v.id == def)) return def;
    return voices.firstOrNull?.id;
  }

  double _fraction(DocSummary d) => _fractions[d.id] ?? 0;

  /// Audio [modelId] would still have to make: what's left for books
  /// already on it, the whole book for the others (switching starts over).
  /// Always made at normal speed, however fast the book is played.
  double? _audioFor(String modelId) {
    var n = 0.0;
    for (final d in _docs) {
      n +=
          remainingAudioSeconds(
            d.totalWords,
            fractionDone: d.engineId == modelId ? _fraction(d) : 0,
          ) ??
          0;
    }
    return n > 0 ? n : null;
  }

  double get _fullS =>
      _docs.fold(0.0, (n, d) => n + (remainingAudioSeconds(d.totalWords) ?? 0));

  double get _fractionDone {
    final full = _fullS;
    if (full <= 0) return 0;
    final left = _docs.fold(
      0.0,
      (n, d) =>
          n +
          (remainingAudioSeconds(d.totalWords, fractionDone: _fraction(d)) ??
              0),
    );
    return 1 - left / full;
  }

  bool get _sameModel => _docs.every((d) => d.engineId == _first.engineId);

  bool get _switching =>
      _modelId != recordingEngine &&
      _docs.any((d) => d.engineId != _modelId || d.voiceId != _voiceId);

  Future<void> _toggleSample(String engineId, String voiceId) async {
    final key = '$engineId/$voiceId';
    final player = _player ??= prepareSampleBackend();
    _playerSub ??= player.stateStream.listen((s) {
      if (s == BackendState.completed && mounted) {
        setState(() => _playing = null);
      }
    });
    if (_playing == key) {
      setState(() => _playing = null);
      await player.pause();
      return;
    }
    // The book that is playing stops while a sample speaks.
    final host = Deps.maybeOf(context)?.player;
    final kept = host?.voiceChoices;
    final current = host?.current;
    if (current != null && current.playing) unawaited(current.pause());
    setState(() {
      _playing = key;
      _sampleLoading = true;
    });
    await player.pause();
    try {
      var file = File(
        '${(await _tempDir()).path}/voice-sample-$engineId-$voiceId.opus',
      );
      if (kept != null) {
        // Kept, so it also plays in the player's voice list, offline.
        file = await kept.sample(key);
      } else if (!_fetched.contains(key)) {
        // Fetched once per sheet: played again, it starts at once.
        final bytes = await widget.api.voiceSample(engineId, voiceId);
        if (bytes == null) throw StateError('no sample');
        await file.writeAsBytes(bytes, flush: true);
        _fetched.add(key);
      }
      if (!mounted || _playing != key) return;
      await player.load(file.path);
      if (!mounted || _playing != key) return;
      setState(() => _sampleLoading = false);
      await player.seek(Duration.zero);
      await player.play();
    } catch (_) {
      if (!mounted || _playing != key) return;
      setState(() {
        _playing = null;
        _error = 'Could not play that voice.';
      });
    }
  }

  static Future<Directory> _tempDir() async {
    try {
      return await getTemporaryDirectory();
    } catch (_) {
      return Directory.systemTemp;
    }
  }

  Future<void> _prepare() async {
    final modelId = _modelId, voiceId = _voiceId;
    if (modelId == null || voiceId == null) return;
    setState(() {
      _busy = true;
      _error = null;
    });
    try {
      for (final d in widget.docs) {
        if (_switching &&
            _docs.contains(d) &&
            (d.engineId != modelId || d.voiceId != voiceId)) {
          await widget.api.setVoice(d.id, modelId, voiceId);
        }
        if (!_jumpQueue) await widget.api.synthesizeAll(d.id);
      }
      // First: the whole selection to the front, in order, in one go.
      if (_jumpQueue) {
        await widget.api.enqueue([
          for (final d in widget.docs) d.id,
        ], position: 0);
      }
      prepareDownloadDefault = _download;
      if (mounted) {
        Navigator.of(context).pop((
          count: widget.docs.length,
          first: _jumpQueue,
          download: _download,
        ));
      }
    } catch (e) {
      if (!mounted) return;
      setState(() {
        _busy = false;
        _error = e is ApiException && e.status == 400
            ? 'Your computer did not accept that voice. Try another.'
            : 'Could not reach your computer. Try again.';
      });
    }
  }

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final scheme = theme.colorScheme;
    final language = _language;
    final full = _fullS;
    final done = _fractionDone;
    final summary = [
      if (language != null) languageName(language),
      if (full > 0)
        '${formatEstimate(full)} of audio'
            '${done > 0 ? ', ${wholePercent(done)}% already prepared' : ''}',
    ].join(' · ');

    final header = Padding(
      padding: const EdgeInsets.fromLTRB(Space.s9, 0, Space.s9, Space.s4),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Text('Prepare on computer', style: theme.textTheme.titleLarge),
          const SizedBox(height: Space.s2),
          Text(
            widget.docs.length == 1
                ? ownDirection(_first.title)
                : '${widget.docs.length} books',
            style: theme.textTheme.titleSmall,
            maxLines: 2,
            overflow: TextOverflow.ellipsis,
          ),
          if (summary.isNotEmpty)
            Text(
              summary,
              key: const Key('prepare-summary'),
              style: theme.textTheme.bodySmall?.copyWith(
                color: scheme.onSurfaceVariant,
              ),
            ),
          if (_docs.length < widget.docs.length)
            Text(
              'Books read by a person keep their narrator.',
              key: const Key('prepare-narrated'),
              style: theme.textTheme.bodySmall?.copyWith(
                color: scheme.onSurfaceVariant,
              ),
            ),
        ],
      ),
    );

    final models = _models;
    final Widget body;
    if (_loadError != null) {
      body = Padding(
        padding: const EdgeInsets.all(Space.s9),
        child: Column(
          mainAxisSize: MainAxisSize.min,
          children: [
            Text(_loadError!, textAlign: TextAlign.center),
            const SizedBox(height: Space.s6),
            OutlinedButton(onPressed: _load, child: const Text('Try again')),
          ],
        ),
      );
    } else if (models == null) {
      body = const Loading(inset: true);
    } else {
      // What stays in place under the list needs this much; on a small screen
      // with a large font it scrolls along instead.
      final tight =
          MediaQuery.sizeOf(context).height * 0.85 <
          MediaQuery.textScalerOf(context).scale(460);
      final list = [
        _sectionHead(context, 'Voice model', 'Times for your computer'),
        for (final m in models) _modelTile(context, m),
        ..._voiceSection(context),
      ];
      final footer = _footer(context, done);
      return Column(
        mainAxisSize: MainAxisSize.min,
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          if (!tight) header,
          Flexible(
            child: ListView(
              shrinkWrap: true,
              children: [if (tight) header, ...list, if (tight) ...footer],
            ),
          ),
          if (!tight) ...footer,
        ],
      );
    }

    return SingleChildScrollView(
      child: Column(
        mainAxisSize: MainAxisSize.min,
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [header, body],
      ),
    );
  }

  /// Under the voices: what the choice costs, the two switches, the buttons.
  List<Widget> _footer(BuildContext context, double done) {
    final theme = Theme.of(context);
    final scheme = theme.colorScheme;
    return [
      if (_error != null)
        Padding(
          padding: const EdgeInsets.fromLTRB(Space.s9, Space.s4, Space.s9, 0),
          child: Text(
            _error!,
            key: const Key('prepare-error'),
            style: TextStyle(color: scheme.error),
          ),
        ),
      const Divider(height: 17),
      // Pinned, not at the end of the voice list: it is what the
      // choice above costs, and a long list would scroll it away.
      if (_switching && done > 0 && _voiceId != null)
        Padding(
          key: const Key('prepare-redo-warning'),
          padding: const EdgeInsets.fromLTRB(
            Space.s9,
            Space.s2,
            Space.s9,
            Space.s4,
          ),
          child: Row(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              Icon(
                Icons.info_outline_rounded,
                size: 20,
                color: scheme.onSurfaceVariant,
              ),
              const SizedBox(width: Space.s6),
              Expanded(
                child: Text(
                  _narrated
                      ? 'This voice will read instead of the human narrator. '
                            'The audiobook stays on your computer, and you '
                            'can choose it again.'
                      : _sameModel && _first.engineId != null
                      ? 'The ${wholePercent(done)}% already prepared '
                            'with ${_modelName(_first.engineId!)} will be '
                            'prepared again with the new voice.'
                      : 'Audio already prepared in another voice will be '
                            'prepared again with the new voice.',
                  style: theme.textTheme.bodyMedium?.copyWith(
                    color: scheme.onSurfaceVariant,
                  ),
                ),
              ),
            ],
          ),
        ),
      SwitchListTile(
        key: const Key('prepare-download'),
        contentPadding: const EdgeInsets.symmetric(horizontal: Space.s9),
        title: const Text('Send to this phone when it is ready'),
        value: _download,
        onChanged: _busy ? null : (v) => setState(() => _download = v),
      ),
      SwitchListTile(
        key: const Key('prepare-first'),
        contentPadding: const EdgeInsets.symmetric(horizontal: Space.s9),
        title: const Text('Prepare before other books'),
        value: _jumpQueue,
        onChanged: _busy ? null : (v) => setState(() => _jumpQueue = v),
      ),
      Padding(
        padding: const EdgeInsets.fromLTRB(
          Space.s9,
          Space.s2,
          Space.s9,
          Space.s4,
        ),
        child: OverflowBar(
          alignment: MainAxisAlignment.end,
          overflowAlignment: OverflowBarAlignment.end,
          spacing: Space.s4,
          children: [
            TextButton(
              onPressed: () => Navigator.of(context).pop(),
              child: const Text('Cancel'),
            ),
            FilledButton(
              key: const Key('prepare-confirm'),
              onPressed: _busy || _modelId == null || _voiceId == null
                  ? null
                  : _prepare,
              child: Text(
                widget.docs.length == 1
                    ? 'Prepare'
                    : 'Prepare ${widget.docs.length}',
              ),
            ),
          ],
        ),
      ),
    ];
  }

  String _modelName(String id) =>
      _models?.where((m) => m.id == id).firstOrNull?.displayName ?? id;

  Widget _sectionHead(BuildContext context, String title, String meta) {
    final theme = Theme.of(context);
    return Padding(
      padding: const EdgeInsets.fromLTRB(
        Space.s9,
        Space.s7,
        Space.s9,
        Space.s2,
      ),
      child: Row(
        children: [
          Expanded(
            child: Text(
              title,
              style: theme.textTheme.labelLarge?.copyWith(
                color: theme.colorScheme.primary,
              ),
            ),
          ),
          const SizedBox(width: Space.s4),
          Flexible(
            child: Text(
              meta,
              textAlign: TextAlign.end,
              style: theme.textTheme.labelSmall?.copyWith(
                color: theme.colorScheme.onSurfaceVariant,
              ),
            ),
          ),
        ],
      ),
    );
  }

  Widget _modelTile(BuildContext context, VoiceModel m) {
    final language = _language;
    final speaks = modelSpeaks(m, _engines[m.id], language);
    final usable = _usable(m);
    final selected = m.id == _modelId;
    final est = formatEstimate(prepareSeconds(_audioFor(m.id), m));
    final String? subtitle;
    if (!speaks) {
      subtitle =
          "Doesn't speak ${language != null ? languageName(language) : 'this language'}";
    } else if (!m.isReady) {
      subtitle = switch (m.state) {
        'error' => "Couldn't start on your computer",
        'starting' ||
        'downloading' ||
        'loading' => 'Getting ready on your computer…',
        _ => 'Turn it on in Kotoba on your computer',
      };
    } else if (est != null) {
      subtitle = 'Ready in $est';
    } else if (_audioFor(m.id) == null &&
        _docs.every((d) => d.engineId == m.id) &&
        _fullS > 0) {
      subtitle = 'Already prepared';
    } else {
      subtitle = null;
    }
    return ListTile(
      key: Key('prepare-model-${m.id}'),
      contentPadding: const EdgeInsets.symmetric(horizontal: Space.s9),
      enabled: usable && !_busy,
      selected: selected,
      title: Row(
        children: [
          Flexible(child: Text(m.displayName)),
          if (_sameModel && m.id == _first.engineId) ...[
            const SizedBox(width: Space.s4),
            const _Tag('current'),
          ],
        ],
      ),
      subtitle: subtitle == null ? null : Text(subtitle),
      trailing: Icon(
        selected
            ? Icons.radio_button_checked_rounded
            : Icons.radio_button_unchecked_rounded,
      ),
      onTap: () => setState(() {
        _modelId = m.id;
        final voices = voicesFor(_engines[m.id], _language);
        if (!voices.any((v) => v.id == _voiceId)) {
          _voiceId = _defaultVoice(m.id);
        }
      }),
    );
  }

  List<Widget> _voiceSection(BuildContext context) {
    final modelId = _modelId;
    if (modelId == null) return const [];
    final language = _language;
    final voices = voicesFor(_engines[modelId], language);
    if (voices.isEmpty) return const [];
    final n = voices.length;
    return [
      _sectionHead(
        context,
        'Voice',
        '$n ${n == 1 ? 'voice' : 'voices'}'
            '${language != null ? ' in ${languageName(language)}' : ''}',
      ),
      // The book's own voice first, then the user's own mixes and voices
      // (#331): in a list of 29 they were out of sight at the end.
      for (final v in [
        ...voices.where((v) => _isCurrent(modelId, v)),
        ...voices.where((v) => !_isCurrent(modelId, v) && v.isOwn),
        ...voices.where((v) => !_isCurrent(modelId, v) && !v.isOwn),
      ])
        _voiceTile(context, modelId, v, voices),
    ];
  }

  /// The voice every book in the sheet has now.
  bool _isCurrent(String modelId, EngineVoice v) =>
      _sameModel &&
      modelId == _first.engineId &&
      _docs.every((d) => d.voiceId == v.id);

  Widget _voiceTile(
    BuildContext context,
    String modelId,
    EngineVoice v,
    List<EngineVoice> all,
  ) {
    final key = '$modelId/${v.id}';
    final playing = _playing == key;
    final selected = v.id == _voiceId;
    final name = voiceName(v, all);
    return ListTile(
      key: Key('prepare-voice-${v.id}'),
      contentPadding: const EdgeInsets.only(left: Space.s6, right: Space.s9),
      enabled: !_busy,
      selected: selected,
      leading: SampleButton(
        key: Key('prepare-play-${v.id}'),
        name: name,
        playing: playing,
        loading: _sampleLoading,
        onPressed: _busy
            ? null
            : () {
                setState(() => _voiceId = v.id);
                unawaited(_toggleSample(modelId, v.id));
              },
      ),
      title: Row(
        children: [
          Flexible(child: Text(name)),
          if (_isCurrent(modelId, v)) ...[
            const SizedBox(width: Space.s4),
            const _Tag('current'),
          ],
        ],
      ),
      subtitle: v.description == null ? null : Text(v.description!),
      // The same pick-one marker as the models above.
      trailing: Icon(
        selected
            ? Icons.radio_button_checked_rounded
            : Icons.radio_button_unchecked_rounded,
      ),
      onTap: () => setState(() => _voiceId = v.id),
    );
  }
}

class _Tag extends StatelessWidget {
  const _Tag(this.text);
  final String text;

  @override
  Widget build(BuildContext context) {
    final scheme = Theme.of(context).colorScheme;
    return Container(
      padding: const EdgeInsets.symmetric(horizontal: Space.s3, vertical: 1),
      decoration: BoxDecoration(
        color: scheme.secondaryContainer,
        borderRadius: BorderRadius.circular(Radii.sm),
      ),
      child: Text(
        text,
        style: Theme.of(
          context,
        ).textTheme.labelSmall?.copyWith(color: scheme.onSecondaryContainer),
      ),
    );
  }
}
