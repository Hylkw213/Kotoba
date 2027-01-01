import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'package:flutter/foundation.dart';
import 'package:shared_preferences/shared_preferences.dart';

import '../logic/prepare_estimate.dart';
import '../protocol/models.dart';
import 'app_state.dart';

/// How a voice of the computer is written down: "kokoro/af_heart".
String voiceKey(String engineId, String voiceId) => '$engineId/$voiceId';

/// One of the computer's voices, with the model it belongs to.
typedef ComputerVoice = ({VoiceModel model, EngineVoice voice});

extension ComputerVoiceKey on ComputerVoice {
  String get key => voiceKey(model.id, voice.id);
}

/// A book the user wants in another voice of the computer, until the
/// computer has been told.
class VoiceRequest {
  const VoiceRequest({
    required this.docId,
    required this.engineId,
    required this.voiceId,
    required this.name,
  });
  final String docId;
  final String engineId;
  final String voiceId;

  /// The voice's name, to show.
  final String name;

  String get key => voiceKey(engineId, voiceId);

  factory VoiceRequest.fromJson(Map<String, dynamic> j) => VoiceRequest(
    docId: j['doc_id'] as String,
    engineId: j['engine_id'] as String,
    voiceId: j['voice_id'] as String,
    name: j['name'] as String,
  );
  Map<String, dynamic> toJson() => {
    'doc_id': docId,
    'engine_id': engineId,
    'voice_id': voiceId,
    'name': name,
  };
}

/// What the player's voice list needs to work without the computer: the
/// computer's voices as last seen, the samples played before, the user's
/// favourites, and the voices asked for that the computer doesn't know of
/// yet.
class VoiceChoices extends ChangeNotifier {
  VoiceChoices({
    required this._prefs,
    required this.app,
    required this._samplesDir,
    this.onSent,
    this.retry = const Duration(seconds: 30),
  }) {
    _read();
    app.addListener(_onApp);
    _onApp();
  }

  final SharedPreferences _prefs;
  final AppState app;
  final Directory _samplesDir;

  /// The computer took a request; the book as it is there now.
  final void Function(DocSummary doc)? onSent;

  /// How long to wait after a request that failed while connected.
  final Duration retry;

  static const _voicesKey = 'voice_choices.computer';
  static const _favouritesKey = 'voice_choices.favourites';
  static const _requestsKey = 'voice_choices.requests';

  void _read() {
    try {
      final raw = _prefs.getString(_voicesKey);
      if (raw != null) _voices = _voicesFromJson(jsonDecode(raw) as List);
    } catch (_) {} // asked for again at the next connection
    _favourites.addAll(_prefs.getStringList(_favouritesKey) ?? const []);
    for (final raw in _prefs.getStringList(_requestsKey) ?? const <String>[]) {
      try {
        final r = VoiceRequest.fromJson(
          jsonDecode(raw) as Map<String, dynamic>,
        );
        _requests[r.docId] = r;
      } catch (_) {}
    }
    try {
      for (final f in _samplesDir.listSync()) {
        final name = f.uri.pathSegments.last;
        if (name.endsWith('.opus')) {
          _samples.add(Uri.decodeComponent(name.substring(0, name.length - 5)));
        }
      }
    } on FileSystemException {
      // none yet
    }
  }

  bool _disposed = false;
  bool _connected = false;

  void _onApp() {
    final now = app.isConnected;
    if (now == _connected) return;
    _connected = now;
    if (now) {
      unawaited(refresh());
      unawaited(_send());
    }
  }

  // ---- the computer's voices ----------------------------------------------

  List<ComputerVoice> _voices = const [];

  static List<ComputerVoice> _voicesFromJson(List<dynamic> all) => [
    for (final m in all.cast<Map<String, dynamic>>())
      for (final v in (m['voices'] as List).cast<Map<String, dynamic>>())
        (model: VoiceModel.fromJson(m), voice: EngineVoice.fromJson(v)),
  ];

  /// The voices that can read a book in [language], as last seen. Only of
  /// models that were ready: downloading one is done on the computer.
  List<ComputerVoice> voicesFor(String? language) => [
    for (final v in _voices)
      if (language == null || sameLanguage(v.voice.language, language)) v,
  ];

  /// A voice's name; for one not seen yet, made from its id ("af_heart").
  String nameOf(String key) {
    if (key.startsWith('$recordingEngine/')) return 'Human narrator';
    for (final v in _voices) {
      if (v.key != key) continue;
      return voiceName(v.voice, [
        for (final o in _voices)
          if (o.model.id == v.model.id) o.voice,
      ]);
    }
    final id = key.substring(key.indexOf('/') + 1);
    final word = id.replaceFirst(RegExp(r'^[a-z]{2}_'), '');
    return word.isEmpty ? id : word[0].toUpperCase() + word.substring(1);
  }

  /// Asks the computer for its voices; keeps the list there is if it can't.
  Future<void> refresh() async {
    final api = app.api;
    if (api == null || !app.isConnected) return;
    try {
      final (models, engines) = await (
        api.listModels(),
        api.listEngines(),
      ).wait;
      if (_disposed) return;
      final byId = {for (final e in engines) e.id: e};
      final all = [
        for (final m in models)
          if (m.isReady && (byId[m.id]?.voices.isNotEmpty ?? false))
            {
              ...m.toJson(),
              'voices': [for (final v in byId[m.id]!.voices) v.toJson()],
            },
      ];
      // Nothing ready: the computer may just be starting its voices.
      if (all.isEmpty) return;
      _voices = _voicesFromJson(all);
      await _prefs.setString(_voicesKey, jsonEncode(all));
      _notify();
    } catch (_) {}
  }

  // ---- favourites ----------------------------------------------------------

  final _favourites = <String>{};
  bool isFavourite(String key) => _favourites.contains(key);

  Future<void> toggleFavourite(String key) async {
    if (!_favourites.remove(key)) _favourites.add(key);
    _notify();
    await _prefs.setStringList(_favouritesKey, _favourites.toList());
  }

  /// [all] with the favourites first, else in the same order.
  List<T> favouritesFirst<T>(Iterable<T> all, String Function(T) key) => [
    for (final v in all)
      if (isFavourite(key(v))) v,
    for (final v in all)
      if (!isFavourite(key(v))) v,
  ];

  // ---- requests ------------------------------------------------------------

  final _requests = <String, VoiceRequest>{};

  /// The voice asked for that the computer doesn't know of yet.
  VoiceRequest? requestFor(String docId) => _requests[docId];

  /// Voices the computer refused, by book, until another one is asked for.
  final _refused = <String, String>{};
  String? refusedFor(String docId) => _refused[docId];

  /// Asks the computer to prepare a book in another voice: now when it is in
  /// reach, else as soon as it is. True when it was told right away.
  Future<bool> request(VoiceRequest r) async {
    _requests[r.docId] = r;
    _refused.remove(r.docId);
    _notify();
    await _saveRequests();
    await _send();
    return !identical(_requests[r.docId], r) && !_refused.containsKey(r.docId);
  }

  Future<void> cancel(String docId) async {
    if (_requests.remove(docId) == null) return;
    _notify();
    await _saveRequests();
  }

  /// The pairing the requests belong to is gone.
  Future<void> clear() async {
    _requests.clear();
    _refused.clear();
    _voices = const [];
    _notify();
    await _prefs.remove(_voicesKey);
    await _saveRequests();
  }

  Future<void> _saveRequests() => _prefs.setStringList(_requestsKey, [
    for (final r in _requests.values) jsonEncode(r.toJson()),
  ]);

  Future<void>? _sending;
  Timer? _again;

  Future<void> _send() async {
    // One at a time; a request made meanwhile goes in the next round.
    while (_sending != null) {
      await _sending;
    }
    if (_disposed || _requests.isEmpty) return;
    final run = _sending = _sendAll();
    try {
      await run;
    } finally {
      _sending = null;
    }
  }

  Future<void> _sendAll() async {
    for (final r in _requests.values.toList()) {
      final api = app.api;
      if (_disposed || api == null || !app.isConnected) return;
      if (!identical(_requests[r.docId], r)) continue; // cancelled, changed
      DocSummary? doc;
      try {
        doc = await api.setVoice(r.docId, r.engineId, r.voiceId);
        await api.synthesizeAll(r.docId);
      } on ApiException catch (e) {
        // The voice is set: the book plays in it, queued or not. Otherwise
        // the book or the voice is gone there; asking again won't help.
        final no = e.status == 400 || e.status == 404 || e.status == 422;
        if (doc == null && !no) {
          _tryAgain();
          continue;
        }
        if (doc == null && identical(_requests[r.docId], r)) {
          _refused[r.docId] = r.name;
        }
      } catch (e) {
        app.noteTransportError(e);
        _tryAgain();
        return;
      }
      if (_disposed) return;
      if (identical(_requests[r.docId], r)) {
        _requests.remove(r.docId);
        await _saveRequests();
      }
      if (doc != null) onSent?.call(doc);
      _notify();
    }
  }

  void _tryAgain() {
    _again?.cancel();
    if (_disposed) return;
    _again = Timer(retry, () => unawaited(_send()));
  }

  // ---- samples -------------------------------------------------------------

  final _samples = <String>{};

  File _sampleFile(String key) =>
      File('${_samplesDir.path}/${Uri.encodeComponent(key)}.opus');

  /// Whether [key]'s sample plays now: it was played before, or the computer
  /// is there to send it. An audiobook has none.
  bool canSample(String key) =>
      !key.startsWith('$recordingEngine/') &&
      (_samples.contains(key) || app.isConnected);

  /// Keeps a sample, so it plays without the computer from now on.
  Future<File> saveSample(String key, Uint8List bytes) async {
    final f = _sampleFile(key);
    await _samplesDir.create(recursive: true);
    final part = File('${f.path}.part');
    await part.writeAsBytes(bytes, flush: true);
    await part.rename(f.path);
    _samples.add(key);
    _notify();
    return f;
  }

  /// [key]'s sample: the saved one, else from the computer.
  Future<File> sample(String key) async {
    final f = _sampleFile(key);
    if (_samples.contains(key) && await f.exists()) return f;
    final api = app.api;
    if (api == null || !app.isConnected) throw StateError('no computer');
    final at = key.indexOf('/');
    final bytes = await api.voiceSample(
      key.substring(0, at),
      key.substring(at + 1),
    );
    if (bytes == null) throw StateError('no sample');
    return saveSample(key, bytes);
  }

  void _notify() {
    if (!_disposed) notifyListeners();
  }

  @override
  void dispose() {
    _disposed = true;
    _again?.cancel();
    app.removeListener(_onApp);
    super.dispose();
  }
}
