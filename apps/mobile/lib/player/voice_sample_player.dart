import 'dart:async';
import 'dart:io';

import 'package:flutter/foundation.dart';
import 'package:path_provider/path_provider.dart';

import 'audio_backend.dart';

/// Plays one voice sample at a time, for lists of voices to try. Rows ask it
/// whether theirs is the one playing.
class VoiceSamplePlayer extends ChangeNotifier {
  VoiceSamplePlayer({AudioBackend Function()? backend})
    : _make = backend ?? JustAudioBackend.new;
  final AudioBackend Function() _make;
  AudioBackend? _player;
  StreamSubscription<BackendState>? _sub;
  bool _disposed = false;

  /// The sample playing or being fetched; null when quiet.
  String? playing;

  /// [playing] is still being fetched.
  bool loading = false;

  /// The sample that could not be played last, until another one is tried.
  String? failed;

  void _set({String? playing, bool loading = false, String? failed}) {
    if (_disposed) return;
    this.playing = playing;
    this.loading = loading;
    this.failed = failed;
    notifyListeners();
  }

  /// Plays [key]'s sample ([file] gets or makes it), or stops it when it is
  /// the one playing.
  Future<void> toggle(String key, Future<File> Function() file) async {
    if (playing == key) return stop();
    final p = _player ??= _make();
    _sub ??= p.stateStream.listen((s) {
      if (s == BackendState.completed && !loading) _set();
    });
    _set(playing: key, loading: true);
    await p.pause();
    try {
      final f = await file();
      if (_disposed || playing != key) return;
      await p.load(f.path);
      if (_disposed || playing != key) return;
      await p.seek(Duration.zero);
      _set(playing: key);
      await p.play();
    } catch (_) {
      if (!_disposed && playing == key) _set(failed: key);
    }
  }

  Future<void> stop() async {
    _set();
    await _player?.pause();
  }

  /// A file for a sample in the cache folder.
  static Future<File> tempFile(String name) async {
    Directory dir;
    try {
      dir = await getTemporaryDirectory();
    } catch (_) {
      dir = Directory.systemTemp;
    }
    final safe = name.replaceAll(RegExp(r'[^A-Za-z0-9._-]'), '_');
    return File('${dir.path}/voice-sample-$safe');
  }

  @override
  void dispose() {
    _disposed = true;
    unawaited(_sub?.cancel());
    unawaited(_player?.dispose());
    super.dispose();
  }
}
