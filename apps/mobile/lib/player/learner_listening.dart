import 'dart:async';
import 'dart:io';

import 'package:flutter/foundation.dart' show ValueNotifier, listEquals;

import '../protocol/models.dart' show ApiException;
import '../protocol/text_models.dart' show ChunkWord;
import '../state/reading_settings.dart';
import 'audio_backend.dart';
import 'learning_model.dart';
import 'logic/pacing.dart';
import 'logic/read_along.dart' show ReadAlongIndex, ReadPoint;
import 'player_controller.dart';
import 'voice_sample_player.dart' show VoiceSamplePlayer;

/// Listening modes for language learners (#325), as on the desktop
/// (`apps/web/src/player/learnerListening.ts`): a pause after each sentence,
/// each sentence more than once, its translation read out after it. And the
/// paces of `logic/pacing.dart`: stops inside a sentence, and the turtle
/// button, which says one sentence again slowly.
///
/// It watches the position and steps in just before a sentence ends. A pause
/// of its own is a gap: the player still shows "playing", so Pause during one
/// stops for real.
class LearnerListening {
  LearnerListening({
    required this.learning,
    required this.settings,
    this.onNoVoice,
    this.onStops,
    AudioBackend Function()? clipBackend,
    Stream<void>? soundTaken,
  }) : _makeClip = clipBackend ?? JustAudioBackend.new {
    // The book is paused in a gap, so its player lets this pass; it must not
    // go on by itself after it.
    _takenSub = soundTaken?.listen((_) {
      if (inGap) unawaited(_c.pause());
    });
  }
  StreamSubscription<void>? _takenSub;

  final LearningModel learning;
  final ReadingSettings Function() settings;

  /// No voice on the computer reads the translation's language.
  final void Function()? onNoVoice;

  /// Told the timings of a part with where to stop between its words.
  final void Function(String chunkId, List<ChunkWord> words)? onStops;
  final AudioBackend Function() _makeClip;

  /// How long before a sentence's end to step in.
  static const stepInMs = 30;

  late PlayerController _c;
  void attach(PlayerController c) => _c = c;

  /// The sentence that is said again slowly; [pauseAfter]: the book was not
  /// playing when it was asked for.
  final turtle =
      ValueNotifier<({String sentence, Turtle how, bool pauseAfter})?>(null);

  /// Its sentence was reached; how often another was heard before that.
  bool _begun = false;
  int _strayed = 0;

  String? _at;
  int _times = 1;

  /// The words of this sentence were said one by one already; now whole.
  bool _spelled = false;

  /// On once the playhead is well before the sentence's end, so stepping in
  /// happens once each time it is heard.
  bool _armed = false;
  Timer? _stepIn;

  /// The last stop made inside the sentence (ms of the book).
  double _lastStop = -1;

  /// The sentence gone back to: late positions of the one after it are not
  /// a new sentence.
  String? _expect;
  DateTime? _expectUntil;

  _Gap? _gapNow;
  _Gap? get _gap => _gapNow;
  set _gap(_Gap? g) {
    if (identical(g, _gapNow)) return;
    _gapNow = g;
    if (!_closed) _c.gapChanged();
  }

  bool get inGap => _gap != null;

  /// In a silence between sentences, not only a stop between two words.
  bool get betweenSentences => _gap?.long ?? false;

  AudioBackend? _clip;
  final _clips = <String, Future<File?>>{};

  Pace get _pace => settings().paceOf(learning.language());

  /// The silence after a sentence of [lengthMs]; null: until Play.
  int? _pauseMs(double lengthMs) => switch (settings().pauseAfter) {
    PauseAfter.none => 0,
    PauseAfter.off => ((_pace.after ?? 0) * 1000).round(),
    PauseAfter.short => 2000,
    // As long as the sentence took, and a breath: time to say it.
    PauseAfter.length => lengthMs.round() + 500,
    PauseAfter.untilPlay => null,
  };

  bool get _inPieces =>
      learning.language() != null &&
      (turtle.value != null || _pace != Pace.normal);

  /// Only with the timings of the words is the end of a sentence known.
  bool get _on {
    final s = settings();
    return learning.language() != null &&
        (_inPieces || _pauseMs(0) != 0 || s.repeat > 1 || s.bilingual);
  }

  /// Where to stop inside a sentence, and the speed to read it at.
  ({Stops? stops, double speed}) _within(bool exact) {
    final book = _c.speed <= 0 ? 1.0 : _c.speed;
    if (turtle.value case final t?) {
      return exact
          ? (stops: t.how.stops, speed: t.how.speed)
          : (stops: null, speed: noStopsSpeed);
    }
    final p = _pace, at = book * p.speed;
    if (p.stops == null || (p.stops == Stops.words && _spelled)) {
      return (stops: null, speed: at);
    }
    if (exact) return (stops: p.stops, speed: at * p.rate);
    return (
      stops: null,
      speed: p.stops == Stops.words ? at * noStopsSpeed : at,
    );
  }

  /// Ends a gap without going on: Pause, a seek, the book closed.
  void cancel() {
    _stepIn?.cancel();
    _stepIn = null;
    _armed = false;
    _expect = null;
    final g = _gap;
    _gap = null;
    g?.end();
    unawaited(_clip?.pause());
  }

  /// The user went somewhere: that sentence starts from nothing.
  void moved() => _at = null;

  /// Where the playhead is in the text, when that is known.
  ({ReadAlongIndex idx, ReadPoint p, String id, List<ChunkWord> words})?
  _here() {
    final ra = _c.readAlong, idx = ra?.index, map = _c.map;
    final hit = map?.locate(_c.positionMs);
    if (ra == null || idx == null || hit == null) return null;
    // Also with the text not on screen, which fetches them otherwise.
    final part = idx.entryOf(hit.segment.chunkId);
    if (part == null) return null;
    final next = [for (final e in idx.entries.skip(part).take(2)) e.id];
    ra.prefetchWords(next);
    if (_inPieces) unawaited(_wantStops(next));
    final words = ra.wordsFor(hit.segment.chunkId);
    if (words == null || words.isEmpty) return null;
    final p = idx.locate(map, _c.positionMs, words: words);
    final id = p == null ? null : idx.entries[p.entry].sentenceId(p.sentence);
    return id == null ? null : (idx: idx, p: p!, id: id, words: words);
  }

  void onPosition() {
    if (!_on) {
      unawaited(_c.readAt(null));
      return;
    }
    if (_gap != null || !_c.playing) return;
    final h = _here();
    if (h == null) {
      // The words' times are still on their way: at its speed already.
      if (_at == null) unawaited(_c.readAt(_within(true).speed));
      return;
    }
    final (:idx, :p, :id, :words) = h;
    if (_expect case final e?) {
      if (id != e && DateTime.now().isBefore(_expectUntil!)) return;
      _expect = null;
    }
    if (id != _at) {
      _at = id;
      _times = 1;
      // What could not be fetched is tried again at another sentence.
      _failedClips
        ..forEach(_clips.remove)
        ..clear();
      _armed = _spelled = false;
      _lastStop = -1;
      _stepIn?.cancel();
      _stepIn = null;
    }
    if (turtle.value case final t?) {
      if (t.sentence == id) {
        _begun = true;
      } else if (_begun || ++_strayed > 10) {
        turtle.value = null; // the user went elsewhere
      }
    }
    final how = _within(words.first.exact);
    unawaited(_c.readAt(how.speed));
    final entry = idx.entries[p.entry], map = _c.map!;
    final segment = map.locate(_c.positionMs)!.segment;
    final range = _c.readAlong!.book?.sentences[id];
    if (range == null) return;
    // Each position moves the next moment to step in.
    _stepIn?.cancel();
    final pos = _c.positionMs;
    if (how.stops case final stops?) {
      if (pos < _lastStop - 100) _lastStop = -1; // back to the start
      for (final s in _stops(idx, p.entry, p.sentence, id, words, stops)) {
        final at = segment.startMs + s.at * 1000;
        final wait = s.waitS(stops, how.speed);
        if (at <= pos - 20 || at <= _lastStop + 100 || wait == 0) continue;
        _after((at - pos) / how.speed, () {
          if (!_reached(at)) return;
          _lastStop = at;
          unawaited(_breathe(at.round(), wait));
        });
        break;
      }
    }
    // It goes on in the next part of the text.
    if (range.end > entry.chunk.charEnd) return;
    final end = p.sentence + 1 < entry.sentences.length
        ? idx.seekMs(map, p.entry, p.sentence + 1, words: words)
        : segment.endMs;
    if (end == null) return;
    final left = (end - stepInMs - pos) / how.speed;
    if (left > 60) {
      if (!_armed && settings().bilingual) {
        if (_translationAfter(id) case final t?) unawaited(_clipFor(t));
      }
      _armed = true;
    }
    // A stop comes first: the positions after it bring the end.
    if (!_armed || (_stepIn?.isActive ?? false)) return;
    _after(left, () {
      if (!_reached((end - stepInMs).toDouble())) return;
      _armed = false;
      // It can have begun in a part before this one.
      final start = _startOf(id) ?? segment.startMs;
      unawaited(_step(id, (end - start) / how.speed));
    });
  }

  /// Positions come a few times a second: the moment itself is timed.
  void _after(double ms, void Function() then) {
    if (ms > 1500) return;
    _stepIn = Timer(Duration(milliseconds: ms.round().clamp(0, 1500)), () {
      if (_c.playing && _gap == null && _on) then();
    });
  }

  /// Whether the voice got there: not when it waits for its audio, or the
  /// user went elsewhere.
  bool _reached(double ms) => (_c.positionMs - ms).abs() < 700;

  /// The stops of a sentence, worked out once.
  List<Stop> _stops(
    ReadAlongIndex idx,
    int entry,
    int sentence,
    String id,
    List<ChunkWord> words,
    Stops how,
  ) {
    final e = idx.entries[entry], chapter = e.chunk.chapterId;
    final language = learning.language() ?? '';
    Set<int>? ends;
    if (chapter != null && (language == 'zh' || language == 'ja')) {
      final range = _c.readAlong!.book!.sentences[id]!;
      final found = learning.wordEnds(chapter, id);
      if (found == null) {
        unawaited(
          learning.wordsOf(chapter, id).then((_) {}, onError: (Object _) {}),
        );
      } else {
        ends = {for (final n in found) range.start - e.chunk.charStart + n};
      }
    }
    final key = [id, entry, how, identityHashCode(words), ends != null];
    if (!listEquals(key, _knownFor)) {
      final span = e.sentences[sentence];
      _knownFor = key;
      _known = stopsIn(
        [
          for (final w in words)
            if (e.codePoints.unit(w.charStart) case final at
                when at >= span.start && at < span.end)
              w,
        ],
        how,
        language,
        e.chunk.text,
        e.codePoints,
        ends,
      );
    }
    return _known;
  }

  List<Object>? _knownFor;
  List<Stop> _known = const [];

  /// Asks the computer where to stop between the words: it listens to the
  /// sound for that, so it is asked only for a pace that stops, one part at
  /// a time. Without it, it stops at the words' own times.
  Future<void> _wantStops(List<String> chunks) async {
    if (_asking) return;
    final api = learning.api();
    final voice = _c.preparedVoice?.call()?.split('/');
    final ra = _c.readAlong;
    if (api == null || voice == null || voice.length < 2 || ra == null) return;
    if (_within(true).stops == null) return;
    for (final id in chunks) {
      final have = ra.wordsFor(id);
      if (have == null || have.first.stop != null) continue;
      if (_c.readsWithPhone(id)) continue;
      final tried = _askedAt[id], now = DateTime.now();
      if (tried != null && now.difference(tried).inSeconds < 20) continue;
      _askedAt[id] = now;
      _asking = true;
      try {
        final words = await api.chunkWords(
          learning.docId,
          id,
          voice.first,
          voice.skip(1).join('/'),
          stops: true,
        );
        // The same audio still: the voice was not changed meanwhile.
        if (words != null && identical(ra.wordsFor(id), have)) {
          ra.setWords(id, words);
          if (words.any((w) => w.stop != null)) onStops?.call(id, words);
        }
      } catch (_) {
        // Out of reach or busy.
      } finally {
        _asking = false;
      }
      return;
    }
  }

  bool _asking = false;
  final _askedAt = <String, DateTime>{};

  /// A stop between two words: quiet from exactly [atMs] on.
  Future<void> _breathe(int atMs, double waitS) async {
    final gap = _gap = _Gap();
    await _c.backend.pause();
    if (gap.over) return;
    await _c.stepTo(atMs); // the pause can come a bit late
    await gap.wait(Duration(milliseconds: (waitS * 1000).round()));
    await _goOn(gap);
  }

  Future<void> _goOn(_Gap gap) async {
    if (gap.over) return;
    _gap = null;
    await _c.backend.play();
  }

  /// This soon after a sentence began, the one before it is meant.
  static const _justBegunMs = 800;

  /// The turtle button: this sentence again, slowly; once more: word by word.
  Future<void> saySlowly() async {
    if (learning.language() == null || _pressed) return;
    _pressed = true;
    try {
      await _saySlowly();
    } finally {
      _pressed = false;
    }
  }

  /// A press is still waiting: another one is no second press.
  bool _pressed = false;

  Future<void> _saySlowly() async {
    var h = _here();
    // Just opened, or just gone here: its words' times are on their way.
    for (var n = 0; h == null && n < 30; n++) {
      await Future<void>.delayed(const Duration(milliseconds: 100));
      if (_closed) return;
      h = _here();
    }
    if (h == null) return;
    final idx = h.idx, words = h.words, was = turtle.value;
    var (entry, sentence, id) = (h.p.entry, h.p.sentence, h.id);
    int? startOf(int e, int s) => idx.seekMs(
      _c.map,
      e,
      s,
      words: _c.readAlong!.wordsFor(idx.entries[e].id),
    );
    if (was?.sentence != id && _c.playing && !inGap) {
      final start = idx.seekMs(_c.map, entry, sentence, words: words);
      if (start != null && _c.positionMs - start < _justBegunMs) {
        if (sentence > 0) {
          sentence--;
        } else if (entry > 0) {
          entry--;
          sentence = idx.entries[entry].sentences.length - 1;
        }
      }
    }
    id = idx.entries[entry].sentenceId(sentence) ?? id;
    // One that began in the part before starts there.
    while (sentence == 0 &&
        entry > 0 &&
        idx.entries[entry - 1].chunk.sentenceIds.lastOrNull == id) {
      entry--;
      sentence = idx.entries[entry].sentences.length - 1;
    }
    final to = startOf(entry, sentence);
    if (to == null) return;
    final again = was?.sentence == id;
    turtle.value = (
      sentence: id,
      how: again && was!.how == Turtle.slow ? Turtle.words : Turtle.slow,
      pauseAfter: again ? was!.pauseAfter : !_c.playing,
    );
    _begun = false;
    _strayed = 0;
    final part = _c.readAlong!.wordsFor(idx.entries[entry].id) ?? words;
    // Before its first sound.
    await _c.readAt(_within(part.first.exact).speed);
    await _c.seekTo(to);
    _comingBackTo(id);
    if (!_c.playing) await _c.play();
  }

  void _comingBackTo(String id) {
    _expect = id;
    _expectUntil = DateTime.now().add(const Duration(seconds: 1));
  }

  /// Where sentence [id] starts, in the first part of the text that has it.
  int? _startOf(String id) {
    final idx = _c.readAlong?.index;
    if (idx == null) return null;
    for (final (i, e) in idx.entries.indexed) {
      final s = e.indexOfSentence(id);
      if (s == null) continue;
      return idx.seekMs(_c.map, i, s, words: _c.readAlong!.wordsFor(e.id));
    }
    return null;
  }

  /// To the start of [id], heard just now.
  Future<void> _back(String id) async {
    final ms = _startOf(id);
    if (ms == null) return;
    _comingBackTo(id);
    _lastStop = -1;
    return _c.stepTo(ms);
  }

  /// The end of a sentence that was said in pieces; true: nothing more now.
  Future<bool> _afterPieces(String id) async {
    if (turtle.value case final t? when t.sentence == id) {
      turtle.value = null;
      // Heard often enough: on with the next one, whatever the modes.
      _spelled = true;
      _times = _times < settings().repeat ? settings().repeat : _times;
      await _c.readAt(_within(true).speed);
      if (t.pauseAfter) await _c.stopAtSentence();
      return t.pauseAfter;
    }
    if (_spelled || _pace.stops != Stops.words) return false;
    _spelled = true;
    final gap = _gap = _Gap();
    await _c.backend.pause();
    if (gap.over) return true;
    await _c.readAt(_within(true).speed);
    await _back(id); // already: Pause can come in between
    await gap.wait(const Duration(milliseconds: 700));
    await _goOn(gap);
    return true;
  }

  /// The translation read after [sentenceId]: only after the last of the
  /// sentences that were matched together. The computer reads up to 2000
  /// characters at once.
  ({String language, String text})? _translationAfter(String sentenceId) {
    final r = learning.reference;
    if (r == null || learning.api() == null) return null;
    for (final m in r.matches) {
      if (m.sentences.last == sentenceId && m.text.length <= 2000) {
        return (language: r.language, text: m.text);
      }
    }
    return null;
  }

  Future<void> _step(String id, double lengthMs) async {
    if (await _afterPieces(id)) return;
    final s = settings();
    final say = s.bilingual && _times == 1 ? _translationAfter(id) : null;
    final again = _times < s.repeat;
    final pause = _pauseMs(lengthMs);
    if (say == null && !again && pause == 0) return;
    if (again) _times++;
    if (say == null && pause == 0) return _back(id);

    final gap = _gap = _Gap(long: true);
    await _c.backend.pause();
    if (gap.over) return;
    // Where to go on is set first: Pause or a skip during the silence then
    // neither loses the repeat nor is undone by it.
    if (again) await _back(id);
    if (say != null) await _say(gap, say);
    if (gap.over) return;
    if (pause == null) return _c.stopAtSentence();
    await gap.wait(Duration(milliseconds: pause));
    await _goOn(gap);
  }

  Future<void> _say(_Gap gap, ({String language, String text}) t) async {
    final file = await Future.any([_clipFor(t), gap.ended.then((_) => null)]);
    if (gap.over || file == null) return;
    final p = _clip ??= _makeClip();
    final done = Completer<void>();
    final sub = p.stateStream.listen((s) {
      if (s == BackendState.completed && !done.isCompleted) done.complete();
    });
    try {
      final length = await p.load(file.path);
      if (gap.over) return;
      await p.setVolume(_c.volume);
      await p.seek(Duration.zero);
      await p.play();
      await Future.any([
        done.future,
        gap.ended,
        // A player that never says it finished must not end the book here.
        Future<void>.delayed((length ?? const Duration(minutes: 1)) * 1.5),
      ]);
      await p.pause();
    } catch (_) {
      // The book goes on without it.
    } finally {
      await sub.cancel();
    }
  }

  /// Made while the sentence itself is read, so it is there in time.
  Future<File?> _clipFor(({String language, String text}) t) {
    final key = '${t.language}-${t.text}';
    final have = _clips[key];
    if (have != null) return have;
    while (_clips.length >= 4) {
      final old = _clips.remove(_clips.keys.first);
      if (old != null) unawaited(_drop(old));
    }
    return _clips[key] = _fetch(t).then((f) {
      if (f == null) _failedClips.add(key);
      return f;
    });
  }

  final _failedClips = <String>{};

  Future<void> _drop(Future<File?> clip) async {
    try {
      await (await clip)?.delete();
    } catch (_) {}
  }

  /// The sleep timer fades the book: its translation goes along.
  void setVolume(double v) => unawaited(_clip?.setVolume(v));

  int _clipCount = 0;
  Future<File?> _fetch(({String language, String text}) t) async {
    try {
      final bytes = await learning.api()?.say(t.language, t.text);
      if (bytes == null) return null;
      learning.noVoice = false;
      final f = await VoiceSamplePlayer.tempFile(
        'translation-${learning.docId}-${_clipCount++}',
      );
      return await f.writeAsBytes(bytes);
    } on ApiException catch (e) {
      if (e.status == 409) onNoVoice?.call();
      return null;
    } catch (_) {
      return null; // out of reach: the book goes on without it
    }
  }

  bool _closed = false;
  Future<void> dispose() async {
    _closed = true;
    cancel();
    unawaited(_takenSub?.cancel());
    turtle.dispose();
    for (final c in _clips.values) {
      unawaited(_drop(c));
    }
    _clips.clear();
    await _clip?.dispose();
  }
}

/// A pause of the listening modes that can be ended early.
class _Gap {
  _Gap({this.long = false});
  final bool long;
  final _ended = Completer<void>();
  bool get over => _ended.isCompleted;
  Future<void> get ended => _ended.future;
  void end() {
    if (!over) _ended.complete();
  }

  Future<void> wait(Duration d) async {
    final passed = Completer<void>();
    final t = Timer(d, passed.complete);
    await Future.any([passed.future, ended]);
    t.cancel();
  }
}
