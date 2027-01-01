import 'dart:async';
import 'dart:typed_data';

import 'package:just_audio/just_audio.dart';
import 'package:kotoba_companion/player/logic/wav.dart';

/// just_audio's player without a platform: plays its list on a clock the
/// test moves ([advance]). Only what `JustAudioStreamBackend` uses.
class FakeAudioPlayer implements AudioPlayer {
  FakeAudioPlayer(this.seconds);

  /// How long a source lasts.
  final double Function(IndexedAudioSource s) seconds;

  final list = <IndexedAudioSource>[];

  /// Every source it was ever given: just_audio holds on to them too.
  final given = <IndexedAudioSource>[];
  int index = 0;
  bool _playing = false;
  ProcessingState _ps = ProcessingState.idle;
  Duration _at = Duration.zero;

  final _pos = StreamController<Duration>.broadcast(sync: true);
  final _idx = StreamController<int?>.broadcast(sync: true);
  final _st = StreamController<PlayerState>.broadcast(sync: true);

  @override
  Stream<Duration> get positionStream => _pos.stream;
  @override
  Stream<PlayerEvent> get playerEventStream =>
      _st.stream.map((s) => PlayerEvent(playing: s.playing));
  @override
  Stream<int?> get currentIndexStream => _idx.stream;
  @override
  Stream<PlayerState> get playerStateStream => _st.stream;
  @override
  bool get playing => _playing;
  @override
  Duration get position => _at;
  @override
  ProcessingState get processingState => _ps;
  @override
  SequenceState get sequenceState => SequenceState(
    sequence: [...list],
    currentIndex: index,
    shuffleIndices: const [],
    shuffleModeEnabled: false,
    loopMode: LoopMode.off,
  );

  void _emit() {
    _st.add(PlayerState(_playing, _ps));
    _idx.add(list.isEmpty ? null : index);
    _pos.add(_at);
  }

  Duration _len(int i) =>
      Duration(milliseconds: (seconds(list[i]) * 1000).round());

  /// Plays on for [d], through the list, until its end.
  void advance(Duration d) {
    if (!_playing || _ps != ProcessingState.ready) return;
    _at += d;
    while (_at >= _len(index)) {
      if (index + 1 >= list.length) {
        _at = _len(index);
        _ps = ProcessingState.completed;
        break;
      }
      _at -= _len(index);
      index++;
    }
    _emit();
  }

  @override
  Future<Duration?> setAudioSources(
    List<AudioSource> sources, {
    bool preload = true,
    int? initialIndex,
    Duration? initialPosition,
    ShuffleOrder? shuffleOrder,
  }) async {
    list
      ..clear()
      ..addAll(sources.cast<IndexedAudioSource>());
    given.addAll(list);
    index = initialIndex ?? 0;
    _at = initialPosition ?? Duration.zero;
    _ps = ProcessingState.ready;
    _emit();
    return _len(index);
  }

  @override
  Future<void> addAudioSource(AudioSource s) async {
    list.add(s as IndexedAudioSource);
    given.add(s);
  }

  @override
  Future<void> removeAudioSourceAt(int i) async {
    list.removeAt(i);
    if (i < index) index--;
  }

  @override
  Future<void> seek(Duration? p, {int? index}) async {
    this.index = index ?? this.index;
    _at = p ?? Duration.zero;
    _ps = ProcessingState.ready;
    _emit();
  }

  @override
  Future<void> play() async {
    _playing = true;
    _emit();
  }

  @override
  Future<void> pause() async {
    _playing = false;
    _emit();
  }

  @override
  Future<void> stop() async {
    _playing = false;
    _ps = ProcessingState.idle;
    _emit();
  }

  @override
  Future<void> setSpeed(double s) async {}
  @override
  Future<void> setVolume(double v) async {}
  @override
  Future<void> dispose() async {}
  @override
  dynamic noSuchMethod(Invocation i) => super.noSuchMethod(i);
}

/// Seconds of a WAV, or null when the bytes are something else.
double? wavSeconds(List<int> bytes) {
  try {
    return readWav(Uint8List.fromList(bytes)).seconds;
  } catch (_) {
    return null;
  }
}
