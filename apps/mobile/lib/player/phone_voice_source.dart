import 'dart:async';
import 'dart:math' as math;
import 'dart:typed_data';

import '../phone_speaker.dart';
import '../protocol/book_text.dart';
import '../protocol/code_points.dart';
import '../protocol/models.dart';
import '../protocol/stream_source.dart';
import '../protocol/text_models.dart';
import '../state/phone_voices.dart';
import 'logic/read_along.dart';
import 'logic/wav.dart';

/// The phone voice could not read a part.
class PhoneVoiceFailed implements Exception {
  PhoneVoiceFailed(this.problem);
  final PhoneVoiceProblem problem;
  @override
  String toString() => 'PhoneVoiceFailed(${problem.name})';
}

/// Speaking was given up because playback moved elsewhere.
class SpeechCancelled implements Exception {}

/// One part of the book as the phone voice spoke it.
class SpokenPart {
  SpokenPart(this.durationS, this.words, this.sentences, this.textLength);
  final double durationS;

  /// When each word starts, or (an engine that doesn't say) each sentence.
  final List<ChunkWord> words;

  /// Where each sentence starts: in the text, and in the audio.
  final List<({int char, double startS})> sentences;
  final int textLength;
}

/// A [ChunkSource] that can read the book with Android's own voice: always,
/// or where [inner] (the audio saved on the phone and the computer's) has
/// nothing to play. The audio it makes is played like any other.
///
/// Once the phone voice has started it goes on: the voice only changes back
/// when asked to ([usePhone]), never in the middle of a sentence.
class PhoneVoiceSource implements ChunkSource, SavedChunks, GrowingSource {
  PhoneVoiceSource({
    required this.inner,
    required this.voices,
    required this.language,
    required this.texts,
    required this.online,
    this.innerWords,
    this.onSpoken,
    bool? choice,
    this.only = false,
  }) : _phone = choice ?? voices.mode == PhoneVoiceMode.always,
       _chosen = choice ?? voices.mode == PhoneVoiceMode.always;

  final ChunkSource inner;
  final PhoneVoices voices;
  final String? language;

  /// The book's parts, from the phone or the computer.
  final Future<List<TextChunk>> Function() texts;

  /// There is no other voice for this book, whatever the settings say.
  final bool only;

  /// Whether the computer is in reach.
  final bool Function() online;

  /// Saved word timings of [inner]'s audio.
  final Future<List<ChunkWord>?> Function(String chunkId)? innerWords;

  /// Told the timings of each part the phone voice has read.
  final void Function(String chunkId, List<ChunkWord> words)? onSpoken;

  @override
  bool get growing {
    final s = inner;
    return s is GrowingSource && (s as GrowingSource).growing;
  }

  bool _phone;
  bool _disposed = false;

  /// The user picked the phone voice, here or for every book: it isn't standing
  /// in for audio that isn't there.
  bool _chosen;

  /// The phone voice only reads for want of prepared audio.
  bool get standsIn => _phone && !_chosen;

  /// The phone voice reads what comes next.
  bool get phone => _phone;

  List<StreamChunk> _chunks = const [];

  /// [inner] opened with the same parts, so its durations line up.
  bool _innerOpen = false;
  List<double?> _innerDurations = const [];

  final _parts = <String, SpokenPart>{};
  String? _spokenBy; // the voice of [_parts]
  final _audio = <String, Uint8List>{}; // the last few, for stepping back
  static const _keepAudio = 4;

  /// Who read each part that was handed out: the phone voice, or not.
  final _byPhone = <String, bool>{};

  bool get _may => only || voices.mode != PhoneVoiceMode.off;

  // ---- the book ----------------------------------------------------------

  Map<String, TextChunk>? _text;
  BookText? _book;

  Future<Map<String, TextChunk>> _texts() async {
    final have = _text;
    if (have != null) return have;
    final all = await texts();
    // Exact sentences when they are at hand; else the text is split here.
    _book = await inner
        .bookText()
        .timeout(const Duration(seconds: 1))
        .then<BookText?>((b) => b, onError: (Object _) => null);
    return _text = {for (final c in all) c.id: c};
  }

  @override
  Future<StreamBook> open() async {
    if (_may) unawaited(voices.load());
    try {
      final b = await inner.open();
      _chunks = b.chunks;
      _innerDurations = b.durationsS;
      _innerOpen = true;
    } catch (e) {
      // Nothing prepared here and no computer (or no voice chosen there):
      // the text is enough for the phone voice.
      if (!_may || (e is! StreamOffline && e is! ApiException)) rethrow;
      final List<TextChunk> all;
      try {
        all = (await _texts()).values.toList()
          ..sort((a, b) => a.index.compareTo(b.index));
      } catch (_) {
        throw e;
      }
      if (all.isEmpty) rethrow;
      _chunks = [
        for (final c in all)
          if (!c.skipped)
            StreamChunk(
              id: c.id,
              index: c.index,
              sentenceIds: c.sentenceIds,
              textLength: c.text.length,
              chapterId: c.chapterId,
            ),
      ];
    }
    if (_may) await voices.load();
    return StreamBook(_chunks, _durations());
  }

  List<double?> _durations() => [
    for (var i = 0; i < _chunks.length; i++)
      if (_byPhone[_chunks[i].id] ?? _phone)
        _parts[_chunks[i].id]?.durationS
      else if (i < _innerDurations.length)
        _innerDurations[i]
      else
        null,
  ];

  @override
  Future<List<double?>> durations() async {
    if (!_phone && _innerOpen) _innerDurations = await inner.durations();
    return _durations();
  }

  /// The durations known without asking anyone.
  List<double?> knownDurations() => _durations();

  /// The phone voice's speaking rate, once it has been heard.
  double? get charsPerSecond {
    if (!_phone) return null;
    final v = voices.voiceFor(language);
    return v == null ? null : voices.rateOf(v.id);
  }

  @override
  Future<BookText?> bookText() => inner.bookText();

  // ---- who reads ---------------------------------------------------------

  /// Whether the phone voice reads (or will read) this part.
  bool readsWithPhone(String chunkId) {
    final by = _byPhone[chunkId];
    if (by != null || _phone) return by ?? true;
    if (!_may || online()) return false;
    if (voices.voiceFor(language) == null) return false;
    final i = _chunks.indexWhere((c) => c.id == chunkId);
    return i >= 0 &&
        (i >= _innerDurations.length || _innerDurations[i] == null);
  }

  /// [inner] has nothing to play for [chunkId]: lets the phone voice take
  /// over from there. False when it may not or can't ([problem]).
  Future<bool> takeOver(String chunkId) async {
    if (_phone || !_may) return false;
    if (!await _canRead(chunkId)) return false;
    _phone = true;
    return true;
  }

  /// Why the phone voice could not take over.
  PhoneVoiceProblem? problem;

  Future<bool> _canRead(String chunkId) async {
    await voices.loadFor(language);
    problem = voices.problemFor(language);
    if (problem != null) return false;
    try {
      return (await _texts()).containsKey(chunkId);
    } catch (_) {
      return false;
    }
  }

  /// Reads with the phone voice from here on, or goes back to [inner].
  Future<void> usePhone(bool on) async {
    _phone = on;
    _chosen = on;
    _byPhone.clear();
    cancel();
    if (on) {
      // Maybe in another of Android's voices than before.
      await voices.load();
      if (voices.voiceFor(language)?.id != _spokenBy) {
        _parts.clear();
        _audio.clear();
      }
    }
    if (!on) await _openInner();
  }

  /// [inner] may have had no connection when the book opened: try again. Only
  /// good when it is still the same text.
  Future<void> _openInner() async {
    if (_innerOpen) {
      try {
        _innerDurations = await inner.durations();
      } catch (_) {}
      return;
    }
    if (!online()) return;
    try {
      final b = await inner.open();
      final same =
          b.chunks.length == _chunks.length &&
          Iterable<int>.generate(
            _chunks.length,
          ).every((i) => b.chunks[i].id == _chunks[i].id);
      if (!same) return;
      _innerDurations = b.durationsS;
      _innerOpen = true;
    } catch (_) {}
  }

  /// Whether prepared audio is there again from chunk [index] on, while the
  /// phone voice is reading for want of it.
  Future<bool> preparedAgain(int index) async {
    if (!_phone || index < 0 || index >= _chunks.length) return false;
    await _openInner();
    if (!_innerOpen) return false;
    return index < _innerDurations.length && _innerDurations[index] != null;
  }

  // ---- audio -------------------------------------------------------------

  @override
  Future<Uint8List?> chunkAudio(String chunkId) async {
    if (_phone) {
      final bytes = await _speak(chunkId);
      _byPhone[chunkId] = true;
      return bytes;
    }
    final bytes = await inner.chunkAudio(chunkId);
    if (bytes != null) _byPhone[chunkId] = false;
    return bytes;
  }

  /// Word timings in the voice that reads [chunkId]. Empty (ask again later)
  /// for a part the phone voice hasn't read yet.
  Future<List<ChunkWord>?> words(String chunkId) async =>
      _byPhone[chunkId] ?? _phone
      ? _parts[chunkId]?.words ?? const []
      : innerWords?.call(chunkId);

  bool hasSpoken(String chunkId) => _parts.containsKey(chunkId);

  /// Where to start in a part, in ms, when [offsetMs] was worked out for a
  /// length of [basisMs] estimated from the text: the start of the sentence
  /// meant.
  int startWithin(String chunkId, int offsetMs, int basisMs) {
    final p = _parts[chunkId];
    if (p == null || offsetMs <= 0 || basisMs <= 0) return 0;
    // The estimate is rounded to whole ms: a character or so of slack.
    final char = offsetMs / basisMs * p.textLength + 1;
    var at = 0.0;
    for (final s in p.sentences) {
      if (s.char <= char) at = s.startS;
    }
    return (at * 1000).round();
  }

  Future<void> _last = Future.value();
  final _making = <String, Future<Uint8List>>{};
  int _epoch = 0;

  /// Gives up on parts still being spoken (playback went elsewhere).
  void cancel() {
    _epoch++;
    _making.clear();
  }

  /// Speaks [chunkId] ahead of its turn, so a change of voice leaves no gap.
  Future<void> prefetch(String chunkId) async {
    if (!_may || _parts.containsKey(chunkId)) {
      return;
    }
    if (!await _canRead(chunkId)) return;
    try {
      await _speak(chunkId);
    } catch (_) {}
  }

  Future<Uint8List> _speak(String chunkId) {
    final have = _audio.remove(chunkId);
    if (have != null) return Future.value(_audio[chunkId] = have);
    return _making[chunkId] ??= () async {
      final epoch = _epoch;
      // One part at a time: the engine has one voice.
      final before = _last;
      final done = Completer<void>();
      _last = done.future;
      try {
        await before;
        return await _make(chunkId, epoch);
      } finally {
        done.complete();
        if (epoch == _epoch) unawaited(_making.remove(chunkId));
      }
    }();
  }

  Future<Uint8List> _make(String chunkId, int epoch) async {
    void check() {
      if (_disposed || epoch != _epoch) throw SpeechCancelled();
    }

    check();
    await voices.loadFor(language);
    final voice = voices.voiceFor(language);
    if (voice == null) {
      throw PhoneVoiceFailed(
        voices.problemFor(language) ?? PhoneVoiceProblem.noVoice,
      );
    }
    final TextChunk? c;
    try {
      c = (await _texts())[chunkId];
    } catch (_) {
      throw ChunkNotSaved(chunkId);
    }
    if (c == null) throw ChunkNotSaved(chunkId);

    final text = c.text;
    final sound = <Pcm>[];
    final words = <ChunkWord>[];
    // Spans and the engine's ranges are string indexes; word timings count
    // code points, as the desktop's do (#272).
    final cp = CodePoints.forChunk(c);
    final starts = <({int char, double startS})>[];
    var at = 0.0; // seconds so far
    for (final s in exactSpans(c, _book) ?? splitSentences(text)) {
      starts.add((char: s.start, startS: at));
      for (final (a, b) in speakable(text, s.start, s.end)) {
        final said = await _say(
          // Line breaks would be read as pauses; the length stays the same.
          text.substring(a, b).replaceAll(_breaks, ' '),
          voice.id,
          check,
        );
        final pcm = said.$1, ranges = said.$2;
        if (ranges.isEmpty) {
          words.add(
            ChunkWord(
              at,
              at + pcm.seconds,
              cp.point(s.start),
              cp.point(s.end),
              sentence: true,
            ),
          );
        }
        for (var i = 0; i < ranges.length; i++) {
          final r = ranges[i];
          final end = i + 1 < ranges.length
              ? ranges[i + 1].frame / pcm.rate
              : pcm.seconds;
          words.add(
            ChunkWord(
              at + r.frame / pcm.rate,
              at + end,
              cp.point(a + r.start),
              cp.point(a + r.end),
            ),
          );
        }
        sound.add(pcm);
        at += pcm.seconds;
      }
    }
    // Nothing to say ("* * *"): a short silence.
    if (sound.isEmpty) {
      sound.add(const _Silence().pcm);
      at = sound.first.seconds;
    }
    // The engine pauses after a sentence by itself; a heading needs more.
    final pause = sound.last.silence(c.isHeading ? 0.5 : 0.05);
    sound.add(pause);
    final total = at + pause.seconds;
    final wav = joinWav(sound);
    check();
    if (_spokenBy != voice.id) {
      _parts.clear(); // changed in Settings meanwhile
      _audio.clear();
      _spokenBy = voice.id;
    }
    _parts[chunkId] = SpokenPart(total, words, starts, text.length);
    _audio[chunkId] = wav;
    if (_audio.length > _keepAudio) _audio.remove(_audio.keys.first);
    if (text.length > 200) voices.learnRate(voice.id, text.length / total);
    onSpoken?.call(chunkId, words);
    return wav;
  }

  /// One sentence; an engine that fails is started afresh and asked once
  /// more.
  Future<(Pcm, List<SpokenRange>)> _say(
    String text,
    String voiceId,
    void Function() check,
  ) async {
    for (var again = false; ; again = true) {
      check();
      try {
        final s = await voices.speaker.speak(text, voiceId);
        final pcm = readWav(s.wav);
        return (
          pcm,
          [
            for (final r in s.ranges)
              if (r.start >= 0 && r.end > r.start && r.end <= text.length)
                (
                  start: r.start,
                  end: r.end,
                  frame: math.min(math.max(r.frame, 0), pcm.frames),
                ),
          ],
        );
      } on SpeechFailed catch (e) {
        check();
        if (e.voiceGone) {
          // Removed in Android's settings: the next try picks another one.
          await voices.refresh();
          throw PhoneVoiceFailed(
            voices.problemFor(language) ?? PhoneVoiceProblem.failed,
          );
        }
        if (again) throw PhoneVoiceFailed(PhoneVoiceProblem.failed);
      } on FormatException {
        if (again) throw PhoneVoiceFailed(PhoneVoiceProblem.failed);
      }
      await voices.speaker.reset();
    }
  }

  @override
  Future<int?> nextSaved(int from) async {
    final Object s = inner;
    return s is SavedChunks ? s.nextSaved(from) : null;
  }

  @override
  Future<void> release() => inner.release();

  @override
  Future<void> prioritize(List<String> chunkIds) async {
    if (!_phone) return inner.prioritize(chunkIds);
    // Asked for anyway when the phone voice only stands in, so the computer
    // can take over again; never in the way of reading.
    if (!standsIn || !online()) return;
    final ready = {
      for (var i = 0; i < _innerDurations.length; i++)
        if (_innerDurations[i] != null) _chunks[i].id,
    };
    final missing = [
      for (final id in chunkIds)
        if (!ready.contains(id)) id,
    ];
    if (missing.isEmpty) return;
    try {
      await inner.prioritize(missing);
    } catch (_) {}
  }

  void dispose() {
    _disposed = true;
    cancel();
    _audio.clear();
  }
}

class _Silence {
  const _Silence();
  Pcm get pcm => Pcm(24000, 1, Uint8List(24000));
}

final _breaks = RegExp(r'[\r\n\t]');
final _sayable = RegExp(r'[\p{L}\p{N}]', unicode: true);

/// Android's engines take at most 4000 characters at a time.
const maxSpokenChars = 3500;

/// The pieces of `text[start, end)` to hand to the engine: the whole
/// sentence, cut at spaces when it is very long; nothing when there is
/// nothing to say in it.
List<(int, int)> speakable(String text, int start, int end) {
  final out = <(int, int)>[];
  while (start < end) {
    var to = end;
    if (end - start > maxSpokenChars) {
      to = text.lastIndexOf(' ', start + maxSpokenChars);
      if (to <= start) to = start + maxSpokenChars;
    }
    if (_sayable.hasMatch(text.substring(start, to))) out.add((start, to));
    start = to;
  }
  return out;
}
