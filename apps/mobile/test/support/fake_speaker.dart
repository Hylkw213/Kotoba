import 'dart:async';
import 'dart:typed_data';

import 'package:kotoba_companion/phone_speaker.dart';
import 'package:kotoba_companion/player/logic/wav.dart';

const englishVoice = AndroidVoice(
  id: 'en-a',
  language: 'en-US',
  label: 'English (United States)',
);
const otherEnglishVoice = AndroidVoice(
  id: 'en-b',
  language: 'en-US',
  label: 'English (United States)',
);

/// Android's engine, faked: a tenth of a second for each character.
class FakeSpeaker implements PhoneSpeaker {
  FakeSpeaker({
    this.found = const AndroidVoices(
      hasEngine: true,
      voices: [englishVoice, otherEnglishVoice],
    ),
    this.ranges = true,
  });
  AndroidVoices found;

  /// Whether it says where the words are.
  bool ranges;
  final said = <String>[];
  final voiceIds = <String>{};
  int resets = 0, settingsOpened = 0;

  /// Fails this many times, from the sentence containing [failOn] on.
  int failures = 0;
  String failOn = '';

  /// When set, every sentence waits for it.
  Completer<void>? gate;

  static const rate = 1000;

  @override
  Future<AndroidVoices> voices() async => found;

  @override
  Future<SpokenSentence> speak(String text, String voiceId) async {
    await gate?.future;
    if (failures > 0 && text.contains(failOn)) {
      failures--;
      throw SpeechFailed('engine error');
    }
    said.add(text);
    voiceIds.add(voiceId);
    final wav = joinWav([Pcm(rate, 1, Uint8List(text.length * 100 * 2))]);
    return (
      wav: wav,
      ranges: !ranges
          ? const <SpokenRange>[]
          : [
              for (final m in RegExp(r'\w+').allMatches(text))
                (start: m.start, end: m.end, frame: m.start * 100),
            ],
    );
  }

  @override
  Future<void> reset() async => resets++;
  @override
  Future<bool> openSettings() async {
    settingsOpened++;
    return true;
  }
}
