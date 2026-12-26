import 'dart:async';

import 'package:audio_session/audio_session.dart';
import 'package:just_audio/just_audio.dart';

enum BackendState { idle, loading, ready, completed }

/// The audio engine behind the player. Tests substitute a fake so no
/// platform channel is needed.
abstract class AudioBackend {
  Stream<Duration> get positionStream;
  Stream<bool> get playingStream;
  Stream<BackendState> get stateStream;

  /// Loads a local file; returns its duration when known.
  Future<Duration?> load(String path);
  Future<void> play();
  Future<void> pause();
  Future<void> seek(Duration position);
  Future<void> setSpeed(double speed);
  Future<void> setVolume(double volume);
  Future<void> dispose();
}

/// Another app took the sound (a call), or the headphones went away. A player
/// pauses by itself then, but only one that is playing.
Stream<void> soundTaken() async* {
  final AudioSession session;
  try {
    session = await AudioSession.instance;
  } catch (_) {
    return; // no audio session here (tests)
  }
  final out = StreamController<void>();
  final subs = [
    session.becomingNoisyEventStream.listen(out.add),
    session.interruptionEventStream.listen((e) {
      if (e.begin && e.type != AudioInterruptionType.duck) out.add(null);
    }),
  ];
  try {
    yield* out.stream;
  } finally {
    for (final s in subs) {
      unawaited(s.cancel());
    }
  }
}

/// [AudioBackend] on `just_audio` (ExoPlayer).
class JustAudioBackend implements AudioBackend {
  JustAudioBackend({AudioPlayer? player}) : _p = player ?? AudioPlayer() {
    // At the end just_audio stays "playing" (#214): that would keep the play
    // button on pause and Android's media session on playing. Paused there,
    // a seek doesn't start playback by itself either.
    _end = _p.playerStateStream.listen((s) {
      if (s.playing && s.processingState == ProcessingState.completed) {
        unawaited(_p.pause().catchError((Object _) {}));
      }
    });
  }
  final AudioPlayer _p;
  late final StreamSubscription<PlayerState> _end;

  @override
  Stream<Duration> get positionStream => _p.positionStream;

  /// Not playing once the end is reached, also before the pause lands.
  @override
  Stream<bool> get playingStream => _p.playerStateStream
      .map((s) => s.playing && s.processingState != ProcessingState.completed)
      .distinct();
  @override
  Stream<BackendState> get stateStream => _p.playerStateStream.map((s) {
    switch (s.processingState) {
      case ProcessingState.idle:
        return BackendState.idle;
      case ProcessingState.loading:
      case ProcessingState.buffering:
        return BackendState.loading;
      case ProcessingState.ready:
        return BackendState.ready;
      case ProcessingState.completed:
        return BackendState.completed;
    }
  });

  @override
  Future<Duration?> load(String path) async {
    try {
      // Spoken word: duck/pause for other audio, pause when headphones go away.
      final session = await AudioSession.instance;
      await session.configure(const AudioSessionConfiguration.speech());
    } catch (_) {}
    return _p.setFilePath(path);
  }

  // just_audio's play() completes only when playback ends; never await it.
  @override
  Future<void> play() async => unawaited(_p.play());
  @override
  Future<void> pause() => _p.pause();
  @override
  Future<void> seek(Duration position) => _p.seek(position);
  @override
  Future<void> setSpeed(double speed) => _p.setSpeed(speed);
  @override
  Future<void> setVolume(double volume) => _p.setVolume(volume);
  @override
  Future<void> dispose() async {
    await _end.cancel();
    await _p.dispose();
  }
}
