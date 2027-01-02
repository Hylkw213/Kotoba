import 'dart:async';
import 'dart:math' as math;

import 'package:flutter/foundation.dart';
import 'package:flutter/services.dart' show HapticFeedback;

import '../protocol/friendly_error.dart';
import '../protocol/models.dart';
import '../storage/download.dart';
import 'audio_backend.dart';
import 'logic/auto_rewind.dart';
import 'logic/bookmark_anchor.dart';
import 'logic/stream_plan.dart';
import 'stream_backend.dart';
import 'logic/left_off.dart';
import 'logic/phone_clock.dart';
import 'logic/position_guard.dart';
import 'logic/shake_detector.dart';
import 'logic/skip.dart';
import 'logic/sleep_timer.dart';
import 'logic/sync_decision.dart';
import 'logic/timeline_map.dart';
import 'now_playing_reporter.dart';
import 'player_store.dart';
import 'read_along_model.dart';
import 'learner_listening.dart';
import 'learning_model.dart';
import 'text_source.dart';

/// Everything about one loaded book: playback, persistence, sleep timer and
/// desktop position sync. UI and the media session both drive this.
class PlayerController extends ChangeNotifier implements ListenedPlayer {
  PlayerController({
    required this.download,
    required this.backend,
    required this.store,
    this.timeline,
    this.syncer,
    this.fetchDoc,
    this.knownDoc,
    this.nowPlaying,
    this.onStartedPlaying,
    this.beforeFirstPlay,
    this.onClosed,
    this.preparedVoice,
    this.autoRewindEnabled,
    this.shakeToExtendEnabled,
    this.accelerometer,
    TextSource? textSource,
    this.learning,
    this.listening,
    DateTime Function()? now,
    this.saveEvery = const Duration(seconds: 5),
    this.pushEvery = const Duration(minutes: 1),
  }) : _now = now ?? phoneNow {
    listening?.attach(this);
    final t = timeline;
    map = t == null ? null : _mapOf(t);
    if (textSource != null) {
      readAlong = ReadAlongModel(
        textSource,
        onlyTimelineChunks: backend is! StreamingAudioBackend,
      );
    }
  }

  final Download download;
  @override
  final AudioBackend backend;
  final PlayerStore store;
  final Timeline? timeline;
  final PositionSyncer? syncer;

  /// Reports what is playing to the desktop (null: not reported).
  final NowPlayingReporter? nowPlaying;

  /// Called when playback starts (the one-player rule: pause the desktop).
  final void Function()? onStartedPlaying;

  /// Awaited once, before this book's first [play]: a book only looked at
  /// from the Library becomes the loaded one (mini player, headset button,
  /// "last played") then, not when it was opened.
  final Future<void> Function()? beforeFirstPlay;

  /// Called once the book is closed and its audio is no longer used.
  final void Function()? onClosed;

  /// The voice of the prepared audio it plays (`engine/voice`); null when
  /// not known.
  final String? Function()? preparedVoice;
  bool _firstPlayDone = false;

  /// Whether to jump back a little when playback resumes (the global
  /// `auto_rewind` setting, cached on the phone). Null: off.
  final bool Function()? autoRewindEnabled;

  /// Whether a shake extends the sleep timer (the phone-only "Shake to
  /// extend" setting), read live. Null: off.
  final bool Function()? shakeToExtendEnabled;

  /// Accelerometer samples (m/s^2, gravity included). Injectable so tests can
  /// feed a fake stream; subscribed only in the last minutes of a sleep
  /// timer ([shakeWindow]) with the setting on. Null: no shake detection.
  final Stream<AccelSample> Function()? accelerometer;

  /// How many times a shake has extended the sleep timer; the player screen
  /// shows a toast when it changes.
  int shakeExtensions = 0;
  StreamSubscription<AccelSample>? _shakeSub;
  final _shakeDetector = ShakeDetector();

  /// Pause/seek bookkeeping for auto-rewind; see [_applyAutoRewind].
  final _resume = ResumeTracker();

  /// Fetches the desktop's view of this document (null when offline).
  final Future<DocSummary?> Function()? fetchDoc;

  /// The desktop's latest view of this document (what it was opened with,
  /// refreshed by [fetchDoc]); the mini player shows its progress while the
  /// book is still connecting.
  DocSummary? knownDoc;
  final Duration saveEvery;

  /// How often the position goes to the desktop while playing, so another
  /// device can pick up mid-chapter. Only while connected: offline the
  /// pause / background / close pushes queue the position anyway.
  final Duration pushEvery;
  final DateTime Function() _now;
  @override
  TimelineMap? map;

  /// Its translation and words, for language learning (#325).
  final LearningModel? learning;
  final LearnerListening? listening;

  /// The book text shown under the player (null: no text source).
  @override
  ReadAlongModel? readAlong;

  @override
  int positionMs = 0;

  /// The position worth saving: [positionMs] minus any sample the jump filter
  /// took for a glitch (a player reporting a neighbouring chunk's position
  /// for a few events). Seeks and restores set it directly.
  int _savableMs = 0;
  final _saveGuard = PositionJumpFilter();
  int durationMs = 0;
  @override
  bool playing = false;

  /// Whether this book has played at all since it was opened. A book opened
  /// from the Library starts paused; the mini player only appears once it
  /// has actually played.
  bool hasPlayed = false;

  /// The computer has more of this book than was opened here.
  final moreText = ValueNotifier(false);
  BackendState state = BackendState.idle;
  @override
  double speed = 1.0;

  /// The speed it is read at now: a learner's pace can change it for a while
  /// ([readAt]) without touching the one the user chose.
  double get heardSpeed => _readAt ?? speed;
  double? _readAt;

  @override
  Future<void> readAt(double? v) async {
    if (_closed || (v ?? speed) == heardSpeed) return;
    _readAt = v == speed ? null : v;
    await backend.setSpeed(heardSpeed);
  }

  /// How fast the place in the book moves on now: not at all in a learner's
  /// pause, which still shows as playing.
  double get movingSpeed => (listening?.inGap ?? false) ? 0 : heardSpeed;

  /// A learner's pause began or ended.
  @override
  void gapChanged() {
    if (!_closed) notifyListeners();
  }

  /// Whether the phone's own voice reads this part of the text.
  bool readsWithPhone(String chunkId) =>
      _phoneBackend?.readsWithPhone(chunkId) ?? false;

  /// Why the book can't play, in words a person can act on.
  String? error;

  /// The raw error behind [error] (the player's "Details").
  String? errorDetails;

  /// The phone and the desktop stopped far apart: the player asks which one
  /// to continue from (null: nothing to ask).
  PositionChoice? choice;
  DocSummary? _choiceDoc;
  SavedPosition? _choicePhone;

  /// The computer's place that question was answered for: until something
  /// happens there, [recheckDesktop] has nothing new to ask.
  (String?, double, String?)? _answered;
  static (String?, double, String?)? _placeOf(DocSummary? doc) => doc == null
      ? null
      : (doc.positionSentenceId, doc.positionOffsetS, doc.lastActiveAt);

  /// Where the book was when it opened at a restored position (null when it
  /// started from the beginning). Drives the "You left off at" line and the
  /// seek-bar marker; cleared once the user moves away from it.
  int? leftOffMs;
  SleepTimerState sleep = const SleepTimerState.off();
  Duration? sleepRemaining;

  final _subs = <StreamSubscription<dynamic>>[];
  Timer? _saveTimer;
  Timer? _pushTimer;
  Timer? _sleepTimer;
  int _lastChapter = -1;
  int _lastNotifiedMs = -1000;
  double _volume = 1.0;
  bool _closed = false;

  /// Closed: nothing may listen to it or ask it anything any more.
  bool get isClosed => _closed;

  final _onClose = <VoidCallback>[];

  /// [f] runs once when this player closes, before it is disposed: a screen
  /// still showing it must let it go then.
  void whenClosed(VoidCallback f) {
    if (!_closed) _onClose.add(f);
  }

  /// True once the user has played or sought. Until then the position is just
  /// where the book opened, and is neither saved locally nor pushed to the
  /// desktop (opening a book must never overwrite the real position).
  bool _userMoved = false;

  /// When they paused at or picked the place they are at, while the voice is
  /// off: sent later, it must not beat what was read on the computer since.
  DateTime? _movedAt;

  /// The place this controller saved / pushed last. The same place again is
  /// not news: saving it with a fresh time would make the phone look newer
  /// than the computer, and pushing it again would undo a place set on the
  /// computer since (a player still "playing" at the end of a file kept
  /// doing both on its timers, #215).
  ({int ms, String? sentenceId, double offsetS})? _lastSaved;
  ({String sentenceId, double offsetS})? _lastPushed;

  /// Plays chunk audio streamed from the desktop (no export involved).
  bool get isStream => backend is StreamingAudioBackend;
  StreamStatus streamStatus = StreamStatus.ok;
  String? get streamMessage => streamStatusMessage(streamStatus);

  /// What the phone voice is doing (a streamed book only).
  PhoneVoiceState phoneVoice = const PhoneVoiceState();

  /// The stream backend when it can read with the phone voice.
  PhoneVoiceBackend? get _phoneBackend {
    final Object b = backend;
    return b is PhoneVoiceBackend ? b : null;
  }

  TimelineMap _mapOf(Timeline t) =>
      TimelineMap(t, partial: !download.isWhole)..place = _placeIn;

  /// Whether the loaded audio has [sentenceId]: always for a whole book
  /// (or without a sentence), not for a chapter outside a file with only some.
  bool reaches(String? sentenceId) =>
      download.isWhole ||
      sentenceId == null ||
      map?.msForSentence(sentenceId, 0) != null;

  /// See [TimelineMap.place]. Seconds of one voice mean nothing in another,
  /// so a part the phone voice reads starts at the saved sentence. The same
  /// goes for a place saved without seconds: the start of its sentence.
  int? _placeIn(TimelineSegment seg, String sentenceId, double offsetS) {
    final phone = readsWithPhone(seg.chunkId);
    if (!phone &&
        (offsetS > 0 ||
            seg.sentenceIds.isEmpty ||
            sentenceId == seg.sentenceIds.first)) {
      return null;
    }
    final idx = readAlong?.index, m = map;
    final entry = idx?.entryOf(seg.chunkId);
    if (idx == null || m == null || entry == null) return null;
    final i = idx.entries[entry].indexOfSentence(sentenceId);
    if (i == null) return null;
    final ms = idx.seekMs(m, entry, i, words: readAlong!.wordsFor(seg.chunkId));
    if (ms == null) return null;
    final start = ms - seg.startMs;
    // Named by the first sentence that begins here, it can be in the rest of
    // the one before: read that again rather than leave it out.
    final inRest =
        phone &&
        offsetS > 0 &&
        m.anchorSentence(seg, seg.sentenceIds.first) == sentenceId &&
        sentenceId != seg.sentenceIds.first &&
        offsetS * 1000 < start * _voiceSpread;
    return inRest ? 0 : start;
  }

  /// How much longer another voice can take for the same text.
  static const _voiceSpread = 1.25;

  Future<void>? _textLoaded;

  /// Waits (briefly) for the text when [_placeIn] needs it for a place.
  Future<void> _textFor(String? sentenceId, double offsetS) async {
    final m = map;
    if (sentenceId == null || m == null || readAlong?.index != null) return;
    for (final s in m.segments) {
      if (!s.sentenceIds.contains(sentenceId)) continue;
      if (readsWithPhone(s.chunkId) ||
          offsetS <= 0 && s.sentenceIds.first != sentenceId) {
        await _textLoaded?.timeout(
          const Duration(seconds: 2),
          onTimeout: () {},
        );
      }
      return;
    }
  }

  /// Where [ms] is in the book, the way every device understands it: the
  /// sentence, and the seconds into its part. The phone voice saves no
  /// seconds, which means the start of the sentence. [said]: the sentence
  /// being read, also where another one names the place
  /// ([TimelineMap.anchorSentence]).
  ({String sentenceId, double offsetS, String said})? _spotAt(int ms) {
    final m = map;
    final hit = m?.locate(ms);
    if (m == null || hit == null) return null;
    final id = hit.segment.chunkId;
    final offsetS = math.max(0, ms - hit.segment.startMs) / 1000;
    final idx = readAlong?.index;
    final at = idx?.locate(m, ms, words: readAlong!.wordsFor(id));
    final sentence = at == null
        ? null
        : idx!.entries[at.entry].sentenceId(at.sentence);
    final said = sentence ?? hit.segment.sentenceId;
    if (_leavingVoice || readsWithPhone(id)) {
      return (sentenceId: said, offsetS: 0.0, said: said);
    }
    final anchor = m.anchorSentence(hit.segment, said);
    return (
      sentenceId: anchor,
      // 0 would mean the start of that sentence, further on.
      offsetS: anchor == said ? offsetS : math.max(offsetS, 0.001),
      said: said,
    );
  }

  /// Reads on with the phone voice, or with the prepared audio again, from
  /// the start of the sentence being read.
  Future<void> switchVoice({required bool phone}) async {
    final sb = backend, pb = _phoneBackend;
    if (pb == null || sb is! StreamingAudioBackend || _closed) return;
    final spot = _spotAt(_savableMs);
    await pb.useVoice(phone: phone);
    if (_closed) return;
    readAlong?.forgetWords();
    _useTimeline(sb.timeline);
    final ms = spot == null
        ? null
        : map!.msForSentence(
            spot.said,
            spot.said == spot.sentenceId ? spot.offsetS : 0,
          );
    positionMs = (ms ?? positionMs).clamp(0, durationMs);
    _resetSavable();
    await backend.seek(Duration(milliseconds: positionMs));
    _reportNowPlaying();
    notifyListeners();
  }

  bool _leavingVoice = false;

  /// The book is about to be opened again in another prepared voice, in which
  /// this one's seconds mean nothing: the place saved is the sentence.
  void leaveVoice() {
    _leavingVoice = true;
    if (positionMs > 0) _userMoved = true;
  }

  /// Goes on where [old], the same book in another voice, was: no
  /// auto-rewind, and the same sleep timer.
  void continueFrom(PlayerController old) {
    _resume.moved();
    final s = old.sleep;
    if (s.mode == SleepMode.duration) {
      _startSleep(s);
    } else if (s.active) {
      setSleepEndOfChapter();
    }
  }

  /// The stream's lengths changed: the same book on a new timeline.
  void _useTimeline(Timeline t) {
    final end = sleep.chapterEndMs;
    final chapter = end == null
        ? -1
        : chapters.indexWhere((c) => c.endMs == end);
    map = _mapOf(t);
    durationMs = t.durationMs;
    // "End of chapter" stays the end of that chapter.
    if (chapter >= 0 && chapter < chapters.length) {
      sleep = SleepTimerState.endOfChapter(chapters[chapter].endMs);
    }
  }

  bool get hasChapters => map?.hasChapters ?? false;
  bool get canSync => map?.hasSegments ?? false;
  List<TimelineChapter> get chapters => map?.chapters ?? const [];
  int get chapterIndex => map?.chapterIndexAt(positionMs) ?? -1;
  String? get chapterTitle => map?.chapterTitleAt(positionMs);
  bool get loading =>
      state == BackendState.loading || state == BackendState.idle;

  @override
  void notifyListeners() {
    if (!_closed) super.notifyListeners();
  }

  Future<void> init() async {
    _textLoaded = readAlong?.load(map);
    unawaited(learning?.load());
    _subs
      ..add(backend.positionStream.listen(_onPosition))
      ..add(backend.playingStream.listen(_onPlaying))
      ..add(backend.stateStream.listen(_onState));
    final sb = backend;
    if (sb is StreamingAudioBackend) return _initStream(sb);
    try {
      final d = await backend.load(download.path);
      durationMs = d?.inMilliseconds ?? timeline?.durationMs ?? 0;
    } catch (e) {
      error = downloadUnreadableText;
      errorDetails = '${download.filename}: $e';
      notifyListeners();
      return;
    }
    speed = store.speed(download.exportId);
    _readAt = null;
    await backend.setSpeed(speed);
    final book = store.position(PlayerStore.bookId(download.docId));
    await _textFor(book?.sentenceId, book?.offsetS ?? 0);
    final saved = store.placeIn(download, map);
    var localMs = 0;
    if (saved != null) {
      localMs = saved.ms;
      if (durationMs > 0 && localMs >= durationMs - 1000) localMs = 0;
    }
    DocSummary? doc;
    try {
      doc = await fetchDoc?.call().timeout(const Duration(seconds: 4));
    } catch (_) {}
    if (_closed) return;
    if (doc != null) knownDoc = doc;
    await _textFor(doc?.resumeSentenceId, doc?.resumeOffsetS ?? 0);
    if (_closed) return;
    final fromDesktop = desktopStartMs(
      map: map,
      doc: doc,
      localMs: localMs,
      localUpdatedAt: saved?.updatedAt,
    );
    var ms = fromDesktop ?? localMs;
    if (durationMs > 0 && ms > durationMs) ms = durationMs;
    positionMs = ms;
    _resetSavable();
    if (ms > 0) {
      // Not a user move: nothing is saved or pushed until they play/seek.
      await backend.seek(Duration(milliseconds: ms));
      leftOffMs = ms;
    }
    _lastChapter = chapterIndex;
    _askIfApart(doc, saved, localMs);
    notifyListeners();
    _reportNowPlaying();
  }

  /// Streaming start: open the book, then begin at the desktop's position.
  Future<void> _initStream(StreamingAudioBackend sb) async {
    _subs
      ..add(
        sb.statusStream.listen((s) {
          if (_closed) return;
          streamStatus = s;
          notifyListeners();
        }),
      )
      ..add(
        sb.timelineStream.listen((_) {
          if (_closed) return;
          _useTimeline(sb.timeline);
          notifyListeners();
        }),
      );
    final pb = _phoneBackend;
    if (pb != null) {
      _subs.add(
        pb.phoneVoiceStream.listen((s) {
          if (_closed) return;
          phoneVoice = s;
          // The phone voice only stood in while the book opened (the
          // computer was slow to answer): nothing has been heard yet, so
          // go back without asking.
          if (s.preparedAgain && !hasPlayed) {
            unawaited(switchVoice(phone: false));
          }
          notifyListeners();
        }),
      );
    }
    try {
      final d = await backend.load(download.path);
      durationMs = d?.inMilliseconds ?? 0;
    } catch (e) {
      error = e is ApiException
          ? computerErrorText
          : 'Could not reach your computer to stream this book.';
      errorDetails = '$e';
      notifyListeners();
      return;
    }
    map = _mapOf(sb.timeline);
    speed = store.speed(download.exportId);
    _readAt = null;
    await backend.setSpeed(speed);
    DocSummary? doc;
    try {
      doc = await fetchDoc?.call();
    } catch (_) {}
    if (doc != null) knownDoc = doc;
    final saved = store.position(download.exportId);
    await _textFor(saved?.sentenceId, saved?.offsetS ?? 0);
    await _textFor(doc?.resumeSentenceId, doc?.resumeOffsetS ?? 0);
    if (_closed) return;
    final m = map!;
    final ms = streamStartMs(
      m,
      doc,
      localMs: saved?.msOn(m),
      localUpdatedAt: saved?.updatedAt,
    );
    positionMs = ms;
    _resetSavable();
    if (ms > 0) leftOffMs = ms;
    await backend.seek(Duration(milliseconds: ms));
    _askIfApart(doc, saved, saved?.msOn(m));
    notifyListeners();
    _reportNowPlaying();
  }

  // ---- backend events -------------------------------------------------

  void _onPosition(Duration d) {
    if (_closed) return;
    final prev = positionMs;
    positionMs = d.inMilliseconds;
    if (_saveGuard.accept(positionMs, DateTime.now().millisecondsSinceEpoch)) {
      _savableMs = positionMs;
    }
    _afterPositionChange();
    listening?.onPosition();
    _pace();
    // The backend tells it as often as is of use ([PacedBackend]); only tiny
    // steps (a player event between two of them) are not passed on.
    final delta = positionMs - prev;
    if (delta < 0 || (positionMs - _lastNotifiedMs).abs() >= 40) {
      _lastNotifiedMs = positionMs;
      notifyListeners();
    }
  }

  /// The app is on screen. If not, the place comes once a second, except
  /// while a moment in the audio is waited for.
  bool get onScreen => _onScreen;
  bool _onScreen = true;
  set onScreen(bool v) {
    if (_closed || v == _onScreen) return;
    _onScreen = v;
    _pace();
    if (v) _catchUp();
    if (sleep.active) _sleepTick(); // at its new pace
  }

  void _pace() {
    final b = backend;
    if (b is! PacedBackend) return;
    (b as PacedBackend).followed =
        _onScreen ||
        (listening?.stepsIn ?? false) ||
        (sleep.mode == SleepMode.endOfChapter && _sleepIsNear);
  }

  /// Where playback is this moment: [positionMs] can be a second old.
  int get positionNowMs {
    final b = backend;
    if (!playing || b is! PacedBackend) return positionMs;
    return (b as PacedBackend).positionNow?.inMilliseconds ?? positionMs;
  }

  void _catchUp() {
    final b = backend;
    if (_closed || b is! PacedBackend) return;
    final at = (b as PacedBackend).positionNow;
    if (at != null) _onPosition(at);
  }

  /// "Chapter · h:mm:ss" of the restored position, null when not showing.
  String? get leftOffLabel =>
      leftOffMs == null ? null : whereLabel(leftOffMs!, map);

  void _afterPositionChange({bool userSeek = false}) {
    final lo = leftOffMs;
    // Stray position events before playback starts must not clear the marker.
    if (lo != null &&
        (playing || userSeek) &&
        !markerStillRelevant(markerMs: lo, positionMs: positionMs)) {
      leftOffMs = null;
    }
    final c = chapterIndex;
    if (c != _lastChapter) {
      final had = _lastChapter != -1;
      _lastChapter = c;
      if (had) {
        _pushPosition();
        _reportNowPlaying();
      }
    }
  }

  void _onPlaying(bool p) {
    if (_closed || p == playing) return;
    // A learner's pause between two sentences: the book is still playing.
    if (!p && (listening?.inGap ?? false)) return;
    playing = p;
    if (p) {
      hasPlayed = true;
      _userMoved = true;
      _movedAt = null;
      _resume.playing();
      onStartedPlaying?.call();
      _saveTimer ??= Timer.periodic(saveEvery, (_) => _savePosition());
      _pushTimer ??= Timer.periodic(pushEvery, (_) {
        if (syncer?.online ?? false) _pushPosition();
      });
    } else {
      _movedAt = _now(); // however late it is sent, that was when
      _resume.paused(_now());
      _catchUp();
      _saveTimer?.cancel();
      _saveTimer = null;
      _pushTimer?.cancel();
      _pushTimer = null;
      _savePosition();
      _pushPosition();
    }
    _reportNowPlaying();
    notifyListeners();
  }

  void _onState(BackendState s) {
    if (_closed) return;
    state = s;
    if (s == BackendState.completed) {
      _savePosition();
      _pushPosition();
      _reportNowPlaying();
    }
    notifyListeners();
  }

  // ---- transport ------------------------------------------------------

  @override
  Future<void> play() async {
    if (_closed) return;
    // In a learner's pause: Play cuts it short.
    if (listening?.inGap ?? false) {
      listening!.cancel();
      return backend.play();
    }
    final first = beforeFirstPlay;
    if (first != null && !_firstPlayDone) {
      _firstPlayDone = true;
      await first();
      if (_closed) return;
    }
    if (state == BackendState.completed) {
      await seekTo(0, picked: false);
    } else {
      await _applyAutoRewind();
    }
    if (_closed) return;
    await backend.play();
  }

  /// Auto-rewind on resume: jumps back before playback restarts (the player
  /// is still paused, so nothing audible plays at the old spot). Every play
  /// entry (UI, notification, lock screen, Bluetooth, the desktop's remote
  /// play) goes through [play]. Skipped when the setting is off, when
  /// already playing, when the user moved the spot while paused, and for a
  /// freshly opened book that is still at its very start.
  Future<void> _applyAutoRewind() async {
    if (playing || _closed || !(autoRewindEnabled?.call() ?? false)) return;
    if (_resume.isFresh && positionMs <= 500) return;
    final wall = _resume.rewindMs(_now());
    if (wall <= 0) return;
    final m = map;
    final ci = chapterIndex;
    final target = rewindTargetMs(
      positionMs: positionMs,
      // Wall-clock listening time is `speed` times as much audio time.
      rewindMs: (wall * (heardSpeed > 0 ? heardSpeed : 1.0)).round(),
      chapterStartMs: m != null && ci >= 0 ? m.chapters[ci].startMs : null,
      snap: _snapToSentenceStart,
    );
    if (target != null) await seekTo(target, picked: false);
  }

  /// The start of the sentence containing [ms], from the read-along word
  /// timings, when those are already loaded for that chunk (else [ms]).
  int _snapToSentenceStart(int ms) {
    final ra = readAlong, idx = ra?.index, m = map;
    if (ra == null || idx == null || m == null) return ms;
    final hit = m.locate(ms);
    if (hit == null) return ms;
    final words = ra.wordsFor(hit.segment.chunkId);
    if (words == null || words.isEmpty) return ms;
    final point = idx.locate(m, ms, words: words);
    if (point == null) return ms;
    final start = idx.seekMs(m, point.entry, point.sentence, words: words);
    return start == null ? ms : math.min(start, ms);
  }

  @override
  Future<void> pause() async {
    if (_closed) return;
    if (listening?.inGap ?? false) {
      // The audio is paused already: only what the player shows is left.
      listening!.cancel();
      _onPlaying(false);
      return;
    }
    await backend.pause();
  }

  /// Goes to [ms] by itself, not because the user moved ([seekTo]).
  @override
  Future<void> stepTo(int ms) async {
    if (_closed) return;
    positionMs = ms;
    _resetSavable();
    await backend.seek(Duration(milliseconds: ms));
    _afterPositionChange();
    notifyListeners();
  }

  /// Stops between two sentences until Play is pressed; that is no reason to
  /// go back a little.
  @override
  Future<void> stopAtSentence() async {
    await pause();
    _resume.moved();
  }

  Future<void> togglePlay() => playing ? pause() : play();

  /// Play by someone who can see a question: the phone's place would go over a
  /// newer one of the computer, so that is asked about first. A computer that
  /// is slow to answer doesn't keep the book waiting. False when it asks now
  /// and doesn't play.
  Future<bool> playOrAsk() async {
    final asked = choice;
    await recheckDesktop(within: const Duration(seconds: 1));
    if (choice != null && choice != asked) return false;
    await play();
    return true;
  }

  /// How often someone went to a place themselves (a chapter, a bookmark, the
  /// bar, a skip), for the text to go there too.
  int picks = 0;

  /// [picked]: not by the player itself, as it starts to play.
  @override
  Future<void> seekTo(int ms, {bool picked = true}) async {
    // The player screen can still take a tap while the player shuts down.
    if (_closed) return;
    if (picked) picks++;
    final goOn = listening?.inGap ?? false;
    listening
      ?..cancel()
      ..moved();
    final max = durationMs > 0 ? durationMs : ms;
    positionMs = ms.clamp(0, max);
    // On past the chapter the sleep timer stops at: it goes along, or the
    // jump itself would count as that chapter's end.
    final sleepEnd = sleep.chapterEndMs;
    if (sleepEnd != null && positionMs >= sleepEnd) {
      final end = map?.chapterEndMsAt(positionMs);
      if (end != null) sleep = SleepTimerState.endOfChapter(end);
    }
    _resetSavable();
    _userMoved = true;
    _movedAt = playing ? null : _now();
    // Picked again, a place counts as new: the desktop can have moved since.
    _lastSaved = _lastPushed = null;
    _resume.moved(); // the user picked a spot: no rewind on the next play
    await backend.seek(Duration(milliseconds: positionMs));
    if (goOn) await backend.play();
    _afterPositionChange(userSeek: true);
    _reportNowPlaying();
    notifyListeners();
  }

  Future<void> skipBy(Duration d) => seekTo(positionNowMs + d.inMilliseconds);
  Future<void> forward() => skipBy(const Duration(seconds: skipSeconds));
  Future<void> rewind() => skipBy(const Duration(seconds: -skipSeconds));

  /// Only for the computer's remote control: the phone itself has no button
  /// or key that changes chapter.
  Future<void> nextChapter() async {
    final t = map?.nextChapterStartMs(positionNowMs);
    if (t != null) await seekTo(t);
  }

  Future<void> previousChapter() async {
    final t = map?.previousChapterStartMs(positionNowMs);
    if (t != null) await seekTo(t);
  }

  Future<void> jumpToChapter(int i) async {
    if (i < 0 || i >= chapters.length) return;
    await seekTo(chapters[i].startMs);
  }

  Future<void> setSpeed(double v) async {
    if (_closed) return;
    speed = v;
    _readAt = null; // the learner's pace is set again at the next word
    await backend.setSpeed(v);
    await store.saveSpeed(download.exportId, v);
    _reportNowPlaying();
    notifyListeners();
  }

  // ---- phone vs desktop position ------------------------------------

  void _askIfApart(DocSummary? doc, SavedPosition? saved, int? phoneMs) {
    if (_closed) return;
    final c = positionChoice(
      map: map,
      doc: doc,
      phoneMs: phoneMs,
      phoneUpdatedAt: saved?.updatedAt,
      startedMs: positionMs,
    );
    choice = c;
    _choiceDoc = c == null ? null : doc;
    _choicePhone = c == null ? null : saved;
  }

  /// The book is opened again while it is still loaded (its screen was
  /// closed, the book kept in the mini player), so [init] doesn't run: asks
  /// the question again when the computer was active after the phone last
  /// saved its place and the two are far apart (#215). Not while playing,
  /// and not when the phone's place is the newer one: that was already
  /// asked, or chosen, when the book was loaded. [within]: how long the
  /// computer gets to answer.
  Future<void> recheckDesktop({
    Duration within = const Duration(seconds: 4),
  }) async {
    if (_closed || playing || choice != null || fetchDoc == null) return;
    DocSummary? doc;
    try {
      doc = await fetchDoc!().timeout(within);
    } catch (_) {}
    if (_closed || playing || choice != null || doc == null) return;
    if (_placeOf(doc) == _answered) return;
    knownDoc = doc;
    final saved = store.placeIn(download, map);
    final c = positionChoice(
      map: map,
      doc: doc,
      phoneMs: positionMs,
      phoneUpdatedAt: saved?.updatedAt,
      startedMs: positionMs,
    );
    if (c == null || !c.desktopNewer) return;
    choice = c;
    _choiceDoc = doc;
    _choicePhone = saved;
    notifyListeners();
  }

  /// The computer is in reach (again): learning can have been turned on or
  /// off for the book since it was opened, and its translation read there.
  Future<void> refreshLearning() async {
    final l = learning;
    if (_closed || l == null || fetchDoc == null) return;
    DocSummary? doc;
    try {
      doc = await fetchDoc!().timeout(const Duration(seconds: 4));
    } catch (_) {}
    if (_closed) return;
    if (doc != null &&
        (doc.learning != (knownDoc?.learning ?? false) ||
            doc.language != knownDoc?.language)) {
      if (doc.language != knownDoc?.language) l.forgetWords();
      knownDoc = doc;
      l.languageChanged();
      notifyListeners();
    }
    // Also when there is one: more of it can have been made meanwhile.
    if (l.language() != null) await l.load();
  }

  /// Continue from the phone's position ([desktop] false) or the desktop's.
  /// A streamed book's timeline firms up as it plays, so the spot is mapped
  /// again now rather than taken from when the question was asked.
  Future<void> choose({required bool desktop}) async {
    final c = choice, doc = _choiceDoc, m = map;
    choice = null;
    _answered = _placeOf(doc);
    _choiceDoc = null;
    final phone = _choicePhone;
    _choicePhone = null;
    if (c == null) return;
    int target;
    if (desktop) {
      target =
          (m == null || doc?.positionSentenceId == null
              ? null
              : m.msForSentenceOrNext(
                  doc!.positionSentenceId!,
                  doc.positionOffsetS,
                )) ??
          c.desktopMs;
    } else {
      target = isStream ? (phone?.msOn(m) ?? c.phoneMs) : c.phoneMs;
    }
    if (desktop == c.atDesktop) {
      // Already there: stay, nothing to save or push.
      notifyListeners();
      return;
    }
    await seekTo(target);
    leftOffMs = target;
    notifyListeners();
  }

  /// Closes the question, staying where the book is.
  void dismissChoice() {
    choice = null;
    _answered = _placeOf(_choiceDoc);
    _choiceDoc = null;
    _choicePhone = null;
    notifyListeners();
  }

  // ---- persistence + sync --------------------------------------------

  void _resetSavable() {
    _savableMs = positionMs;
    _saveGuard.reset(positionMs, DateTime.now().millisecondsSinceEpoch);
  }

  void _savePosition() {
    if (!_userMoved || (_closed && positionMs == 0)) return;
    // The place in the text too (like [_pushPosition]): a stream's timeline
    // shifts as estimates become real durations, and the book's other copies
    // have timelines of their own.
    final spot = _spotAt(_savableMs);
    final place = (
      ms: _savableMs,
      sentenceId: spot?.sentenceId,
      offsetS: spot?.offsetS ?? 0.0,
    );
    if (place == _lastSaved) return;
    _lastSaved = place;
    final at = _movedAt ?? _now();
    if (!isStream) {
      unawaited(store.savePosition(download.exportId, _savableMs, at));
    }
    if (isStream || spot != null) {
      unawaited(
        store.savePosition(
          isStream ? download.exportId : PlayerStore.bookId(download.docId),
          _savableMs,
          at,
          sentenceId: spot?.sentenceId,
          offsetS: spot?.offsetS ?? 0,
          said: spot?.said,
        ),
      );
    }
    final p = _unsent();
    if (p != null) unawaited(syncer!.remember(p));
  }

  /// The place, when the desktop wasn't told it yet.
  PendingPosition? _unsent() {
    if (syncer == null || !_userMoved) return null;
    final spot = _spotAt(_savableMs);
    if (spot == null ||
        (sentenceId: spot.sentenceId, offsetS: spot.offsetS) == _lastPushed) {
      return null;
    }
    return PendingPosition(
      docId: download.docId,
      sentenceId: spot.sentenceId,
      offsetS: spot.offsetS,
      atMs: (_movedAt ?? _now()).millisecondsSinceEpoch,
    );
  }

  void _pushPosition() {
    final p = _unsent();
    if (p == null) return;
    _lastPushed = (sentenceId: p.sentenceId, offsetS: p.offsetS);
    unawaited(syncer!.push(p));
  }

  /// Where a bookmark made right now would anchor in the book (null when the
  /// book has no timeline yet).
  BookmarkAnchor? bookmarkAnchor() {
    final m = map;
    if (m == null) return null;
    final ra = readAlong;
    final hit = m.locate(positionMs);
    return anchorAt(
      m,
      positionMs,
      index: ra?.index,
      words: hit == null ? null : ra?.wordsFor(hit.segment.chunkId),
    );
  }

  /// Tells the desktop the current state (see [NowPlayingReporter]).
  void _reportNowPlaying() {
    if (_closed) return;
    nowPlaying?.report(this, _nowPlayingState);
  }

  /// The state a transfer to another device starts from (null: nothing
  /// meaningful, e.g. the player failed to open).
  NowPlaying? get snapshot => _nowPlayingState();

  NowPlaying? _nowPlayingState() {
    if (_closed || error != null) return null;
    final spot = _spotAt(_savableMs);
    return NowPlaying(
      docId: download.docId,
      exportId: isStream ? null : download.exportId,
      title: download.docTitle,
      chapterTitle: chapterTitle,
      playing: playing,
      // Same sample as sentence/offset below: the raw positionMs can hold a
      // neighbouring chunk's glitch value that the jump filter rejected.
      positionMs: _savableMs,
      durationMs: durationMs > 0 ? durationMs : null,
      speed: speed,
      sentenceId: spot?.sentenceId,
      offsetS: spot?.offsetS,
    );
  }

  /// App went to the background, or the player's screen closed: persist and
  /// push now (a sentence tapped while paused is not sent before this).
  void onBackground() {
    if (_closed) return; // [close] did
    _savePosition();
    _pushPosition();
  }

  // ---- sleep timer ----------------------------------------------------

  void setSleepAfter(Duration d) =>
      _startSleep(SleepTimerState.after(d, _now()));

  void setSleepEndOfChapter() {
    final end = map?.chapterEndMsAt(positionMs);
    if (end == null) return;
    _startSleep(SleepTimerState.endOfChapter(end));
  }

  /// A shake while the timer runs: back to the original duration (end of
  /// chapter: the end of the next chapter), fade undone, haptic tick.
  void extendSleepByShake() {
    if (_closed || !sleep.active) return;
    final SleepTimerState next;
    if (sleep.mode == SleepMode.duration) {
      next = SleepTimerState.after(sleep.duration!, _now());
    } else {
      final end = sleep.chapterEndMs!;
      final nextEnd = map?.chapterEndMsAt(end + 1);
      if (nextEnd == null || nextEnd <= end) return; // already the last chapter
      next = SleepTimerState.endOfChapter(nextEnd);
    }
    shakeExtensions++;
    _setVolume(1.0);
    _startSleep(next);
    unawaited(HapticFeedback.mediumImpact().catchError((Object _) {}));
    notifyListeners();
  }

  /// How long before the sleep timer ends a shake extends it.
  static const shakeWindow = Duration(minutes: 2);

  /// Listens to the accelerometer only in the last [shakeWindow] of a timer
  /// and with the setting on (battery: it is read 50 times a second);
  /// re-checked on every sleep tick so toggling applies live. Paused, a
  /// chapter's end doesn't come any nearer.
  void _syncShake() {
    final left = sleepRemaining;
    final want =
        sleep.active &&
        left != null &&
        left <= shakeWindow &&
        (playing || sleep.mode == SleepMode.duration) &&
        accelerometer != null &&
        (shakeToExtendEnabled?.call() ?? false);
    if (want && _shakeSub == null) {
      _shakeSub = accelerometer!().listen((s) {
        if (_shakeDetector.addSample(
          s.x,
          s.y,
          s.z,
          _now().millisecondsSinceEpoch,
        )) {
          extendSleepByShake();
        }
      }, onError: (Object _) {});
    } else if (!want && _shakeSub != null) {
      unawaited(_shakeSub!.cancel());
      _shakeSub = null;
    }
  }

  void _startSleep(SleepTimerState s) {
    sleep = s;
    _sleepTick();
  }

  void cancelSleep() {
    _sleepTimer?.cancel();
    _sleepTimer = null;
    sleep = const SleepTimerState.off();
    sleepRemaining = null;
    _syncShake();
    _setVolume(1.0);
    notifyListeners();
  }

  /// The fade begins soon (or nobody has counted yet).
  bool get _sleepIsNear =>
      (sleepRemaining ?? Duration.zero) <
      SleepTimerState.fade + const Duration(seconds: 3);

  void _sleepTick() {
    _sleepTimer?.cancel();
    if (_closed || !sleep.active) return;
    final t = sleep.tick(
      now: _now(),
      positionMs: positionMs,
      speed: heardSpeed,
    );
    if (t.expired) {
      _sleepTimer?.cancel();
      _sleepTimer = null;
      sleep = const SleepTimerState.off();
      sleepRemaining = null;
      _syncShake();
      unawaited(pause().then((_) => _setVolume(1.0)));
      notifyListeners();
      return;
    }
    _setVolume(t.volume);
    final before = sleepRemaining?.inSeconds;
    sleepRemaining = t.remaining;
    _syncShake();
    _pace();
    // Often enough to count down evenly on screen and to fade smoothly.
    _sleepTimer = Timer(
      _onScreen || _sleepIsNear
          ? const Duration(milliseconds: 250)
          : const Duration(seconds: 1),
      _sleepTick,
    );
    if (before != t.remaining?.inSeconds) notifyListeners();
  }

  void _setVolume(double v) {
    if ((v - _volume).abs() < 0.01 && v != 1.0 && v != 0.0) return;
    if (v == _volume) return;
    _volume = v;
    unawaited(backend.setVolume(v));
    listening?.setVolume(v);
  }

  /// 1, or less while the sleep timer fades.
  @override
  double get volume => _volume;

  // ---- lifecycle ------------------------------------------------------

  /// Saves, pushes the final position and releases the engine.
  Future<void> close() async {
    if (_closed) return;
    _savePosition();
    _pushPosition();
    _closed = true;
    await listening?.dispose();
    final told = [..._onClose];
    _onClose.clear();
    for (final f in told) {
      f();
    }
    nowPlaying?.clear(this);
    _pushTimer?.cancel();
    _saveTimer?.cancel();
    _sleepTimer?.cancel();
    await _shakeSub?.cancel();
    _shakeSub = null;
    for (final s in _subs) {
      await s.cancel();
    }
    try {
      await backend.pause();
      await backend.dispose();
    } catch (_) {}
    onClosed?.call();
    readAlong?.dispose();
    learning?.dispose();
    dispose();
  }

  @override
  void dispose() {
    if (!_closed) {
      unawaited(close());
      return;
    }
    super.dispose();
  }
}
