import 'dart:async';
import 'dart:typed_data';

import 'package:audio_session/audio_session.dart';
import 'package:just_audio/just_audio.dart';

import '../protocol/book_text.dart';
import '../protocol/models.dart';
import '../protocol/stream_source.dart';
import 'audio_backend.dart';
import 'logic/position_guard.dart';
import 'logic/stream_plan.dart';
import 'phone_voice_source.dart';
import '../state/phone_voices.dart';

/// An [AudioBackend] that plays a book while the desktop is still
/// synthesizing it: one virtual timeline over all chunks (see
/// [StreamTimeline]), audio fetched chunk by chunk.
abstract class StreamingAudioBackend implements AudioBackend {
  /// The book's virtual timeline (estimated where not synthesized). Valid
  /// after [load].
  Timeline get timeline;
  Stream<void> get timelineStream;

  StreamStatus get status;
  Stream<StreamStatus> get statusStream;
}

/// Whether Android's own voice is reading, and what the player says about it.
class PhoneVoiceState {
  const PhoneVoiceState({
    this.inUse = false,
    this.preparedAgain = false,
    this.problem,
  });

  /// What plays now is the phone voice.
  final bool inUse;

  /// The phone voice stands in for prepared audio, and there is some again.
  final bool preparedAgain;

  /// Why the phone voice can't read on.
  final PhoneVoiceProblem? problem;

  @override
  bool operator ==(Object other) =>
      other is PhoneVoiceState &&
      other.inUse == inUse &&
      other.preparedAgain == preparedAgain &&
      other.problem == problem;
  @override
  int get hashCode => Object.hash(inUse, preparedAgain, problem);
}

/// A [StreamingAudioBackend] that can read with the phone voice.
abstract interface class PhoneVoiceBackend {
  PhoneVoiceState get phoneVoice;
  Stream<PhoneVoiceState> get phoneVoiceStream;

  /// Whether the phone voice reads (or will read) this part.
  bool readsWithPhone(String chunkId);

  /// Changes to the phone voice, or back to prepared audio. Playback holds
  /// until the [seek] that must follow: the timeline is another one.
  Future<void> useVoice({required bool phone});
}

/// How many chunks past the one playing are fetched into the playlist.
const _kFetchAhead = 3;

/// Played chunks kept in the playlist (for stepping back) before pruning.
const _kKeepBehind = 3;
const _kPruneAfter = 8;

// ignore: experimental_member_use
class _Bytes extends StreamAudioSource {
  _Bytes(this.bytes, int chunkIndex) : super(tag: chunkIndex);
  Uint8List bytes;

  /// Lets go of the audio: just_audio keeps every source it was ever given
  /// until the player is disposed, and a book read by the phone voice is
  /// some 170 MB an hour.
  void release() => bytes = Uint8List(0);

  @override
  // ignore: experimental_member_use
  Future<StreamAudioResponse> request([int? start, int? end]) async {
    final s = start ?? 0, e = end ?? bytes.length;
    // ignore: experimental_member_use
    return StreamAudioResponse(
      sourceLength: bytes.length,
      contentLength: e - s,
      offset: s,
      stream: Stream.value(bytes.sublist(s, e)),
      // The phone voice makes WAV, everything else is Ogg/Opus.
      contentType: bytes.isNotEmpty && bytes[0] == 0x52
          ? 'audio/wav'
          : 'audio/ogg',
    );
  }
}

/// [StreamingAudioBackend] on just_audio (ExoPlayer).
///
/// A playlist of in-memory chunk sources grows at the end as chunks arrive,
/// so playback between chunks is gapless. When the next chunk is not
/// synthesized yet the playlist simply runs dry: the backend reports
/// "loading" with [StreamStatus.waiting], keeps the desktop's queue pointed at
/// the chunks coming up, polls with backoff, and continues the moment the
/// chunk is there. Chunks the desktop skips (front matter etc.) are
/// left out of the timeline and never played.
class JustAudioStreamBackend
    implements StreamingAudioBackend, PhoneVoiceBackend, PacedBackend {
  JustAudioStreamBackend({
    required this.source,
    required this.docId,
    AudioPlayer? player,
    this.durationRefresh = const Duration(seconds: 30),
  }) : _p = player ?? AudioPlayer();

  final ChunkSource source;
  final String docId;
  final Duration durationRefresh;
  final AudioPlayer _p;

  final _pos = StreamController<Duration>.broadcast();
  final _playing = StreamController<bool>.broadcast();
  final _state = StreamController<BackendState>.broadcast();
  final _statusC = StreamController<StreamStatus>.broadcast();
  final _tlC = StreamController<void>.broadcast();
  final _subs = <StreamSubscription<dynamic>>[];

  late List<StreamChunk> _chunks;
  late StreamTimeline _tl;
  bool _opened = false;
  bool _disposed = false;
  bool _pumpStarted = false;
  Completer<void>? _wake;
  Timer? _durTimer;

  final _ready = <String>{};
  int _gen = 0;
  int _first = -1, _last = -1; // chunk indexes in the playlist
  int _target = 0, _targetOffsetMs = 0;
  bool _want = false; // the user wants playback (the play button state)

  /// Paused (or stopped) by the listener: the book is no longer asked for
  /// first, until played again. [_asked]: since the last [_letGo], the
  /// desktop was asked to put it first.
  bool _letGone = false;
  bool _asked = false;
  StreamStatus _pumpStatus = StreamStatus.ok; // last pump outcome
  StreamStatus _status = StreamStatus.ok;
  BackendState _lastState = BackendState.idle;
  String _lastPrioKey = '';
  DateTime _lastPrioAt = DateTime.fromMillisecondsSinceEpoch(0);

  /// The source when it can read with the phone voice.
  PhoneVoiceSource? get _pv {
    final Object s = source;
    return s is PhoneVoiceSource ? s : null;
  }

  StreamTimeline _timelineOf(List<double?> durationsS) => StreamTimeline(
    _chunks,
    durationsS,
    chapters: _bookChapters,
    charsPerSecond: _pv?.charsPerSecond,
  );

  @override
  Timeline get timeline => _tl.toTimeline(docId);
  @override
  Stream<void> get timelineStream => _tlC.stream;
  @override
  StreamStatus get status => _status;
  @override
  Stream<StreamStatus> get statusStream => _statusC.stream;

  /// 10 times a second: the word being read is marked in the text.
  late final _ticker = PositionTicker(
    _p,
    _emitPos,
    near: const Duration(milliseconds: 100),
  );

  @override
  Stream<Duration> get positionStream => _pos.stream;
  @override
  set followed(bool v) => _ticker.followed = v;
  @override
  Stream<bool> get playingStream => _playing.stream;
  @override
  Stream<BackendState> get stateStream => _state.stream;

  // ---- setup ------------------------------------------------------------

  @override
  Future<Duration?> load(String path) async {
    try {
      final session = await AudioSession.instance;
      await session.configure(const AudioSessionConfiguration.speech());
    } catch (_) {}
    final book = await source.open();
    _chunks = book.chunks;
    _tl = _timelineOf(book.durationsS);
    _markKnown();
    _opened = true;
    _subs
      ..add(
        _p.currentIndexStream.listen((_) {
          _emitPos();
          _kick(); // room for the next part
        }),
      )
      ..add(_p.playerStateStream.listen(_onPlayerState));
    _ticker.start();
    _emitState();
    unawaited(_loadChapters());
    return Duration(milliseconds: _tl.totalMs);
  }

  List<BookChapter> _bookChapters = const [];

  /// Chapter titles come from the book's text.json; playback never waits on
  /// it, the timeline just gains chapters once it lands.
  Future<void> _loadChapters() async {
    try {
      final b = await source.bookText();
      if (b == null || b.chapters.isEmpty || _disposed) return;
      _bookChapters = b.chapters;
      _tl = _timelineOf(_tl.durationsS);
      _tlC.add(null);
    } catch (_) {}
  }

  void _markKnown() {
    for (var i = 0; i < _chunks.length; i++) {
      if (_tl.isKnown(i)) _ready.add(_chunks[i].id);
    }
  }

  /// With the whole book prepared there is hardly anything to hear: then
  /// this seldom, unless more of the book is on its way.
  static const _knownRefresh = Duration(minutes: 10);
  final _sinceRefresh = Stopwatch()..start();

  bool get _growing {
    final Object s = source;
    return s is GrowingSource && s.growing;
  }

  Future<void> _refreshDurations() async {
    if (_disposed || !_opened) return;
    if (_sinceRefresh.elapsed < _knownRefresh && _tl.allKnown && !_growing) {
      return;
    }
    _sinceRefresh.reset();
    try {
      final d = await source.durations();
      if (_disposed) return;
      // Nothing new: keep the timeline (rebuilding it and the player's map is
      // O(chunks), pointless every 30 s for a finished book).
      _useDurations(d);
    } catch (_) {}
  }

  void _useDurations(List<double?> d) {
    if (_sameDurations(_tl.durationsS, d)) return;
    _tl = _timelineOf(d);
    _markKnown();
    _tlC.add(null);
    _jump.reset(); // the same place can have another time now
    _emitPos();
  }

  static bool _sameDurations(List<double?> a, List<double?> b) {
    if (a.length != b.length) return false;
    for (var i = 0; i < a.length; i++) {
      if (a[i] != b[i]) return false;
    }
    return true;
  }

  // ---- transport ----------------------------------------------------------

  @override
  Future<void> play() async {
    if (_disposed) return;
    _want = true;
    _letGone = false;
    _playing.add(true);
    _ensurePump();
    _kick();
    if (_first >= 0 && !_blocked) unawaited(_p.play());
    _emitState();
  }

  @override
  Future<void> pause() async {
    if (_disposed) return;
    _want = false;
    _letGo();
    _playing.add(false);
    if (_first >= 0) await _p.pause();
    _emitState();
  }

  @override
  Future<void> seek(Duration position) async {
    // A tap on a player screen that is closing still lands here: after
    // dispose the streams are closed, so there is nothing to do (#187).
    if (_disposed) return;
    final at = _tl.locate(position.inMilliseconds);
    _ensurePump();
    final ms = _tl.startMs(at.index) + at.offsetMs;
    _jump.reset(ms, DateTime.now().millisecondsSinceEpoch);
    _lastPosMs = ms;
    _pos.add(Duration(milliseconds: ms));
    if (_first >= 0 && at.index >= _first && at.index <= _last) {
      await _mutate(
        () => _p.seek(
          Duration(milliseconds: at.offsetMs),
          index: at.index - _first,
        ),
      );
      if (_want) unawaited(_p.play());
      _emitState();
      _kick();
      return;
    }
    // Outside what is loaded: restart the playlist at that chunk.
    _gen++;
    _switching = false;
    _pv?.cancel();
    _target = at.index;
    _targetOffsetMs = at.offsetMs;
    _pumpStatus = StreamStatus.ok;
    if (_first >= 0) {
      _first = _last = -1;
      try {
        await _p.stop();
      } catch (_) {}
    }
    _emitState();
    _kick();
  }

  @override
  Future<void> setSpeed(double speed) async {
    if (!_disposed) await _p.setSpeed(speed);
  }

  @override
  Future<void> setVolume(double volume) async {
    if (!_disposed) await _p.setVolume(volume);
  }

  @override
  Future<void> dispose() async {
    if (_disposed) return;
    _letGo();
    _disposed = true;
    _durTimer?.cancel();
    _skipNotice?.cancel();
    _againTimer?.cancel();
    _pv?.dispose();
    _kick();
    await _ticker.stop();
    for (final s in _subs) {
      await s.cancel();
    }
    try {
      await _p.dispose();
    } catch (_) {}
    await _pos.close();
    await _playing.close();
    await _state.close();
    await _statusC.close();
    await _tlC.close();
    await _phoneC.close();
  }

  // ---- the phone voice ----------------------------------------------------

  final _phoneC = StreamController<PhoneVoiceState>.broadcast();
  PhoneVoiceState _phone = const PhoneVoiceState();
  PhoneVoiceProblem? _problem;
  bool _again = false;
  Timer? _againTimer;

  /// Between [useVoice] and the seek after it: nothing is fetched.
  bool _switching = false;

  @override
  PhoneVoiceState get phoneVoice => _phone;
  @override
  Stream<PhoneVoiceState> get phoneVoiceStream => _phoneC.stream;
  @override
  bool readsWithPhone(String chunkId) => _pv?.readsWithPhone(chunkId) ?? false;

  void _syncPhone() {
    final pv = _pv;
    if (pv == null || _disposed || !_opened || _chunks.isEmpty) return;
    final at = _currentChunk;
    final inUse =
        at >= 0 && at < _chunks.length && pv.readsWithPhone(_chunks[at].id);
    // "Always" was asked for: no offers to go back.
    final standsIn = pv.standsIn;
    if (standsIn && _againTimer == null) {
      _againTimer = Timer.periodic(preparedCheck, (_) => _checkPrepared());
    } else if (!standsIn) {
      _againTimer?.cancel();
      _againTimer = null;
      _again = false;
    }
    final s = PhoneVoiceState(
      inUse: inUse,
      preparedAgain: inUse && _again,
      problem: _blocked ? _problem : null,
    );
    if (s == _phone) return;
    _phone = s;
    _phoneC.add(s);
  }

  /// How often to look whether prepared audio can take over again.
  static const preparedCheck = Duration(seconds: 10);

  Future<void> _checkPrepared() async {
    final again = await _pv!.preparedAgain(_currentChunk);
    if (_disposed) return;
    _again = again;
    _syncPhone();
  }

  @override
  Future<void> useVoice({required bool phone}) async {
    final pv = _pv;
    if (pv == null || _disposed) return;
    _gen++;
    _switching = true;
    _problem = null;
    _again = false;
    _target = _currentChunk;
    _targetOffsetMs = 0;
    if (_first >= 0) {
      _first = _last = -1;
      try {
        await _p.stop();
      } catch (_) {}
    }
    await pv.usePhone(phone);
    if (_disposed) return;
    _tl = _timelineOf(pv.knownDurations());
    _ready.clear();
    _markKnown();
    _tlC.add(null);
    _emitState();
  }

  /// [source] has nothing for what comes next: the phone voice reads on, once
  /// what is loaded has played out. False when it can't, or not yet.
  Future<bool> _phoneTakesOver() async {
    final pv = _pv;
    if (pv == null || pv.phone || _disposed) return false;
    final gen = _gen;
    final need = _first < 0 ? _target : _last + 1;
    if (need >= _chunks.length) return false;
    final id = _chunks[need].id;
    if (_first >= 0 && !_runDry) {
      unawaited(pv.prefetch(id)); // ready when its turn comes
      return false;
    }
    final ok = await pv.takeOver(id);
    if (_disposed || gen != _gen) return true;
    _problem = ok ? null : pv.problem;
    return ok;
  }

  // ---- player events -------------------------------------------------------

  int get _currentChunk {
    if (_first < 0) return _target;
    // One snapshot of (sequence, index): reading them separately can pair a
    // new index with the old sequence (e.g. while the front is pruned) and
    // name the neighbouring chunk, a jump of one chunk's length.
    final ss = _p.sequenceState;
    final t = ss.currentSource?.tag;
    if (t is int) return t;
    return _first + (ss.currentIndex ?? 0);
  }

  int _lastPosMs = -1;

  /// Playlist edits in flight (prune, append). just_audio updates its
  /// platform side before its Dart-side sequence, so while one runs the
  /// player's index and tags disagree by a chunk; positions are held and
  /// one is emitted when the edit has settled.
  int _mutating = 0;
  final _jump = PositionJumpFilter();

  Future<T> _mutate<T>(Future<T> Function() edit) async {
    _mutating++;
    try {
      return await edit();
    } finally {
      _mutating--;
      if (_mutating == 0) _emitPos();
    }
  }

  /// The chunk playing and the place in the book; null while the player's
  /// own account of it can't be trusted.
  (int, int)? _place() {
    if (_disposed || !_opened || _first < 0 || _mutating > 0) return null;
    final ss = _p.sequenceState;
    final c = consistentChunk(
      first: _first,
      last: _last,
      currentIndex: ss.currentIndex,
      tag: ss.currentSource?.tag,
    );
    if (c == null || c >= _chunks.length) return null;
    return (c, _tl.startMs(c) + _p.position.inMilliseconds);
  }

  @override
  Duration? get positionNow {
    final ms = _place()?.$2;
    if (ms == null) return null;
    return _jump.accept(ms, DateTime.now().millisecondsSinceEpoch)
        ? Duration(milliseconds: ms)
        : null;
  }

  void _emitPos() {
    if (_pos.isClosed) return;
    final at = _place();
    if (at == null) return;
    final (c, ms) = at;
    if (ms == _lastPosMs) return;
    // Safety net: nothing but a seek moves the position back a second or more
    // within moments (seek() resets the filter).
    if (!_jump.accept(ms, DateTime.now().millisecondsSinceEpoch)) return;
    _lastPosMs = ms;
    _pos.add(Duration(milliseconds: ms));
    if (c != _lastChunk) {
      _lastChunk = c;
      _syncPhone();
    }
  }

  int _lastChunk = -1;

  /// The playlist has been played to its end but the book goes on.
  bool get _runDry =>
      _first >= 0 &&
      _p.processingState == ProcessingState.completed &&
      _last < _chunks.length - 1;

  bool get _blocked => _first < 0 || _runDry;

  void _onPlayerState(PlayerState s) {
    if (_disposed) return;
    // The end of the book: just_audio stays "playing" there (#214), which
    // would keep the pause button and Android's media session on playing.
    if (_first >= 0 &&
        s.processingState == ProcessingState.completed &&
        !_runDry) {
      if (_want) {
        _want = false;
        _playing.add(false);
      }
      if (s.playing) unawaited(_p.pause().catchError((Object _) {}));
    } else if (!s.playing && _want && !_blocked && _first >= 0) {
      // A system pause (call, headphones unplugged) clears the intent; the
      // wait/rebuild states never pause the player themselves.
      _want = false;
      _letGo();
      _playing.add(false);
    } else if (s.playing && !_want && _first >= 0) {
      _want = true;
      _playing.add(true);
    }
    _emitState();
    if (_runDry) _kick();
  }

  /// Durations are refreshed only while playback is wanted (a paused book
  /// doesn't need them, and the requests keep the radio awake).
  void _syncDurTimer() {
    if (_want && _opened && !_disposed) {
      _durTimer ??= Timer.periodic(durationRefresh, (_) => _refreshDurations());
    } else {
      _durTimer?.cancel();
      _durTimer = null;
    }
  }

  void _emitState() {
    _syncDurTimer();
    if (_disposed || _state.isClosed) return;
    _syncPhone();
    final st = _blocked
        ? _pumpStatus
        : _skipNotice != null
        ? StreamStatus.skippedUnsaved
        : StreamStatus.ok;
    if (st != _status) {
      _status = st;
      _statusC.add(st);
    }
    BackendState b;
    if (!_opened) {
      b = BackendState.idle;
    } else if (_blocked) {
      b = BackendState.loading;
    } else {
      switch (_p.processingState) {
        case ProcessingState.idle:
        case ProcessingState.loading:
        case ProcessingState.buffering:
          b = BackendState.loading;
        case ProcessingState.ready:
          b = BackendState.ready;
        case ProcessingState.completed:
          b = BackendState.completed;
      }
    }
    if (b != _lastState || st != StreamStatus.ok) {
      _lastState = b;
      _state.add(b);
    }
  }

  // ---- the pump ------------------------------------------------------------

  void _ensurePump() {
    if (_pumpStarted || _disposed || !_opened) return;
    _pumpStarted = true;
    unawaited(_run());
  }

  /// Something changed while the pump was busy: no sleep after this round.
  bool _kicked = false;

  void _kick() {
    _kicked = true;
    final w = _wake;
    if (w != null && !w.isCompleted) w.complete();
  }

  /// Nothing to do until something happens, and then [_kick] is called: the
  /// next part begins, a seek, Play. In between only the desktop is told
  /// again what comes up, which is for nothing while the book is paused.
  static const _idle = Duration(seconds: 15);
  static const _idlePaused = Duration(minutes: 1);

  /// Paused, a part that isn't there yet is asked for quickly only at first.
  Duration _pollDelay(int attempt) =>
      !_want && attempt > 6 ? const Duration(seconds: 30) : pollDelay(attempt);

  Future<void> _sleep(Duration d) async {
    if (_kicked) return;
    final w = _wake = Completer<void>();
    final t = Timer(d, () {
      if (!w.isCompleted) w.complete();
    });
    await w.future;
    t.cancel();
  }

  Future<void> _run() async {
    var attempt = 0;
    while (!_disposed) {
      Duration? wait;
      _kicked = false;
      try {
        final progressed = await _step();
        if (progressed) {
          attempt = 0;
          continue;
        }
        wait = _pumpStatus == StreamStatus.ok
            ? (_want ? _idle : _idlePaused)
            : _pollDelay(attempt++);
      } on SpeechCancelled {
        continue; // playback moved: go on there
      } on PhoneVoiceFailed catch (e) {
        _problem = e.problem;
        _pumpStatus = StreamStatus.phoneVoice;
        _emitState();
        wait = _pollDelay(attempt++);
      } on WaitsForCard {
        _pumpStatus = StreamStatus.needsCard;
        _emitState();
        wait = const Duration(seconds: 5);
      } on ChunkFailed {
        _pumpStatus = StreamStatus.failed;
        _emitState();
        wait = const Duration(seconds: 5);
      } on ChunkNotSaved {
        if (await _phoneTakesOver() || await _skipUnsaved()) {
          attempt = 0;
          continue;
        }
        _pumpStatus = _problem != null
            ? StreamStatus.phoneVoice
            : StreamStatus.notSaved;
        _emitState();
        wait = _pollDelay(attempt++);
      } on StreamOffline {
        if (await _phoneTakesOver()) {
          attempt = 0;
          continue;
        }
        _pumpStatus = _problem != null
            ? StreamStatus.phoneVoice
            : StreamStatus.offline;
        _emitState();
        wait = _pollDelay(attempt++);
      } catch (_) {
        _pumpStatus = StreamStatus.offline;
        _emitState();
        wait = _pollDelay(attempt++);
      }
      await _sleep(wait);
    }
  }

  /// One unit of work; true when something changed (so the loop goes again
  /// at once), false when it should wait before looking again.
  Future<bool> _step() async {
    if (_chunks.isEmpty || _switching) return false;
    final gen = _gen;
    final cur = _currentChunk;
    final need = _first < 0 ? _target : _last + 1;

    await _prioritize(_first < 0 ? need : cur);
    if (gen != _gen) return true;

    if (await _prune(cur)) return true;

    if (need >= _chunks.length) return false;
    if (_first >= 0 && need - cur > _kFetchAhead) return false;

    final pv = _pv, id = _chunks[need].id;
    // The place to start at was worked out on an estimate when the phone
    // voice hadn't read this part yet.
    final estimated = pv != null && !pv.hasSpoken(id);
    final basisMs = _tl.endMs(need) - _tl.startMs(need);
    final bytes = await source.chunkAudio(id);
    if (_disposed || gen != _gen) return true;
    if (bytes != null && pv != null && pv.readsWithPhone(id)) {
      if (estimated && _first < 0) {
        _targetOffsetMs = pv.startWithin(id, _targetOffsetMs, basisMs);
      }
      _useDurations(pv.knownDurations());
    }
    if (bytes != null) _problem = null;
    if (bytes == null) {
      // Not synthesized yet: it was just prioritized; poll again soon.
      _pumpStatus = StreamStatus.waiting;
      _emitState();
      return false;
    }
    _ready.add(_chunks[need].id);
    final src = _Bytes(bytes, need);
    if (_first < 0) {
      await _mutate(() async {
        final old = [..._loaded];
        _loaded
          ..clear()
          ..add(src);
        try {
          await _p.setAudioSources([
            src,
          ], initialPosition: Duration(milliseconds: _targetOffsetMs));
        } finally {
          for (final s in old) {
            s.release();
          }
        }
        if (gen == _gen) _first = _last = need;
      });
      if (gen != _gen) return true;
      if (_want) unawaited(_p.play());
    } else {
      final wasDry = _runDry;
      await _mutate(() async {
        _loaded.add(src);
        await _p.addAudioSource(src);
        if (gen != _gen) return;
        _last = need;
        if (wasDry) await _p.seek(Duration.zero, index: _last - _first);
      });
      if (gen != _gen) return true;
      if (wasDry) {
        _jump.reset();
        if (_want) unawaited(_p.play());
      }
    }
    _pumpStatus = StreamStatus.ok;
    _emitState();
    return true;
  }

  /// Offline, the chunk that comes next isn't saved: once what is loaded has
  /// played out, go on at the next chunk that is saved (a book downloaded
  /// out of order has gaps). False when there is none, or not yet.
  Future<bool> _skipUnsaved() async {
    final Object s = source;
    if (s is! SavedChunks || _disposed) return false;
    if (_first >= 0 && !_runDry) return false; // still playing; later
    final gen = _gen;
    final need = _first < 0 ? _target : _last + 1;
    final next = await s.nextSaved(need + 1);
    if (next == null || _disposed || gen != _gen) return false;
    _gen++;
    _target = next;
    _targetOffsetMs = 0;
    if (_first >= 0) {
      _first = _last = -1;
      try {
        await _p.stop();
      } catch (_) {}
    }
    final ms = _tl.startMs(next);
    _jump.reset(ms, DateTime.now().millisecondsSinceEpoch);
    _lastPosMs = ms;
    _pos.add(Duration(milliseconds: ms));
    _pumpStatus = StreamStatus.ok;
    // Say so for a few seconds.
    _skipNotice?.cancel();
    _skipNotice = Timer(skipNoticeFor, () {
      _skipNotice = null;
      _emitState();
    });
    _emitState();
    return true;
  }

  /// How long "Skipped a part that isn't on this phone yet" stays up.
  static const skipNoticeFor = Duration(seconds: 6);
  Timer? _skipNotice;

  /// The sources in the playlist, in order.
  final _loaded = <_Bytes>[];

  /// Drops long-played chunks from the front of the playlist (memory).
  Future<bool> _prune(int cur) async {
    if (_first < 0 || cur - _first < _kPruneAfter) return false;
    final drop = cur - _first - _kKeepBehind;
    await _mutate(() async {
      for (var i = 0; i < drop; i++) {
        await _p.removeAudioSourceAt(0);
        if (_loaded.isNotEmpty) _loaded.removeAt(0).release();
        _first++;
      }
    });
    return true;
  }

  /// The listener stopped: the desktop goes back to its own queue instead
  /// of keeping this book first (for 15 minutes after the last ask, and for
  /// good while a paused player kept asking).
  void _letGo() {
    _letGone = true;
    _lastPrioKey = '';
    if (!_asked) return;
    _asked = false;
    unawaited(source.release().catchError((Object _) {}));
  }

  Future<void> _prioritize(int from) async {
    if (_letGone) return;
    final ahead = <String>{
      for (var i = from; i < from + kPriorityAhead && i < _chunks.length; i++)
        if (i >= 0 && _tl.isKnown(i)) _chunks[i].id,
    };
    // While the phone voice stands in, what it has read is still to be
    // prepared (the source leaves out what is).
    final ids = chunksToPrioritize(
      _chunks,
      from,
      _pv?.phone ?? false ? const {} : {..._ready, ...ahead},
    );
    if (ids.isEmpty) return;
    final key = ids.join(',');
    final now = DateTime.now();
    if (key == _lastPrioKey &&
        now.difference(_lastPrioAt) < const Duration(seconds: 15)) {
      return;
    }
    _lastPrioKey = key;
    _lastPrioAt = now;
    try {
      _asked = true;
      await source.prioritize(ids);
    } on StreamOffline {
      _lastPrioKey = ''; // retry next round
      rethrow;
    } catch (_) {
      _lastPrioKey = '';
    }
  }
}
