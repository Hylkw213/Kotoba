import 'dart:async';
import 'dart:io';

import 'package:flutter/services.dart';
import 'package:path_provider/path_provider.dart';

/// One of Android's own text-to-speech voices.
class AndroidVoice {
  const AndroidVoice({
    required this.id,
    required this.language,
    required this.label,
    this.quality = 300,
  });
  final String id;

  /// Language tag ("en-GB").
  final String language;

  /// The language and region in the phone's language ("English (UK)").
  final String label;

  /// Android's 100 (very low) to 500 (very high).
  final int quality;
}

/// The phone's speech engine and the voices Kotoba offers: installed, and
/// not sending the text anywhere.
class AndroidVoices {
  const AndroidVoices({
    required this.hasEngine,
    this.voices = const [],
    this.defaultId,
  });
  static const none = AndroidVoices(hasEngine: false);
  final bool hasEngine;
  final List<AndroidVoice> voices;

  /// The voice chosen in Android's own settings, if it is one of [voices].
  final String? defaultId;

  /// From the `voices` call of `PhoneVoice.kt`.
  factory AndroidVoices.fromChannel(Map<Object?, Object?> m) {
    if (m['engine'] == null) return none;
    final voices = [
      for (final v in (m['voices'] as List?) ?? const [])
        // Voices that need a connection send the book's text to a server.
        // Kotoba promises books stay on the user's own devices.
        if (v is Map && v['network'] == false && v['installed'] != false)
          AndroidVoice(
            id: v['id'] as String,
            language: v['language'] as String,
            label: (v['label'] as String?) ?? v['language'] as String,
            quality: (v['quality'] as num?)?.toInt() ?? 300,
          ),
    ]..sort((a, b) => a.id.compareTo(b.id));
    final def = m['default'] as String?;
    return AndroidVoices(
      hasEngine: true,
      voices: voices,
      defaultId: voices.any((v) => v.id == def) ? def : null,
    );
  }
}

/// Where the engine said a word: characters `[start, end)` of the sentence,
/// from [frame] of the audio on.
typedef SpokenRange = ({int start, int end, int frame});

/// The word places of a sentence of [length] characters, from the numbers
/// `onRangeStart` was called with, three for each word.
///
/// They should be (start, end, frame), but when Android writes to a file it
/// passes them on as (frame, start, end): seen on Android 15 with Google's
/// engine. Both are read. Nothing when they are neither.
List<SpokenRange> spokenRanges(List<int> n, int length) {
  final rows = [
    for (var i = 0; i + 2 < n.length; i += 3) (n[i], n[i + 1], n[i + 2]),
  ];
  bool places(Iterable<(int, int)> r) =>
      r.every((p) => p.$1 >= 0 && p.$1 < p.$2 && p.$2 <= length);
  if (places(rows.map((r) => (r.$1, r.$2)))) {
    return [for (final r in rows) (start: r.$1, end: r.$2, frame: r.$3)];
  }
  if (places(rows.map((r) => (r.$2, r.$3)))) {
    return [for (final r in rows) (start: r.$2, end: r.$3, frame: r.$1)];
  }
  return const [];
}

/// A sentence as the engine spoke it.
typedef SpokenSentence = ({Uint8List wav, List<SpokenRange> ranges});

/// The engine could not speak a sentence.
class SpeechFailed implements Exception {
  SpeechFailed(this.reason, {this.voiceGone = false});
  final String reason;

  /// The voice isn't there any more: asking again won't help.
  final bool voiceGone;
  @override
  String toString() => 'SpeechFailed($reason)';
}

/// Android's text-to-speech. Tests substitute a fake.
abstract class PhoneSpeaker {
  Future<AndroidVoices> voices();

  /// Speaks [text] in [voiceId] into memory; throws [SpeechFailed].
  Future<SpokenSentence> speak(String text, String voiceId);

  /// Starts the engine afresh (after it stopped answering).
  Future<void> reset();

  /// Opens Android's text-to-speech settings, to install a voice.
  Future<bool> openSettings();
}

/// [PhoneSpeaker] over the app's own `PhoneVoice.kt`. The engine can only
/// write to a file, so each sentence takes a detour through the cache folder
/// and its file is deleted as soon as it is read.
class PlatformPhoneSpeaker implements PhoneSpeaker {
  static const _channel = MethodChannel('app.kotoba.companion/tts');

  /// An engine that says nothing for this long is taken for dead.
  static const answerWithin = Duration(seconds: 25);
  int _n = 0;
  Future<Directory>? _dir;

  Future<Directory> _tempDir() => _dir ??= () async {
    final d = Directory('${(await getTemporaryDirectory()).path}/phone_voice');
    // Left by a run that was killed while speaking.
    try {
      if (await d.exists()) await d.delete(recursive: true);
    } catch (_) {}
    return d.create(recursive: true);
  }();

  @override
  Future<AndroidVoices> voices() async {
    try {
      final m = await _channel
          .invokeMapMethod<Object?, Object?>('voices')
          .timeout(const Duration(seconds: 10));
      return m == null ? AndroidVoices.none : AndroidVoices.fromChannel(m);
    } catch (_) {
      return AndroidVoices.none; // not Android, or an engine that won't start
    }
  }

  @override
  Future<SpokenSentence> speak(String text, String voiceId) async {
    final id = 's${_n++}';
    final file = File('${(await _tempDir()).path}/$id.wav');
    try {
      final r = await _channel
          .invokeListMethod<int>('synthesize', {
            'id': id,
            'text': text,
            'voice': voiceId,
            'path': file.path,
          })
          .timeout(answerWithin);
      return (
        wav: await file.readAsBytes(),
        ranges: spokenRanges(r ?? const [], text.length),
      );
    } on PlatformException catch (e) {
      throw SpeechFailed(
        '${e.code}: ${e.message}',
        voiceGone: e.code == 'no_voice' || e.code == 'no_engine',
      );
    } catch (e) {
      throw SpeechFailed('$e');
    } finally {
      try {
        await file.delete();
      } catch (_) {}
    }
  }

  @override
  Future<void> reset() async {
    try {
      await _channel.invokeMethod<void>('reset');
    } catch (_) {}
  }

  @override
  Future<bool> openSettings() async {
    try {
      return await _channel.invokeMethod<bool>('openSettings') ?? false;
    } catch (_) {
      return false;
    }
  }
}
