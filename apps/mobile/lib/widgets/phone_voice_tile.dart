import 'dart:async';
import 'dart:io';

import 'package:flutter/material.dart';

import '../phone_speaker.dart';
import '../player/audio_backend.dart';
import '../player/voice_sample_player.dart';
import '../state/phone_voices.dart';
import 'voice_tile.dart';
import '../theme/tokens.dart';

/// Plays the samples of the phone's voices; tests put a fake here.
AudioBackend Function() phoneVoiceSampleBackend = JustAudioBackend.new;

/// One of Android's voices: a play button, its name and a pick-one marker.
class PhoneVoiceTile extends StatelessWidget {
  PhoneVoiceTile({
    required this.voice,
    required this.voices,
    required this.samples,
    required this.selected,
    required this.onSelect,
    this.sampleText,
    this.name,
    this.subtitle,
    this.favourite,
    this.onFavourite,
  }) : super(key: Key('phone-voice-${voice.id}'));
  final AndroidVoice voice;
  final PhoneVoices voices;
  final VoiceSamplePlayer samples;
  final bool selected;
  final VoidCallback onSelect;

  /// Said in a language Kotoba has no sample sentence for.
  final String? sampleText;

  /// Instead of the name with its language.
  final String? name;
  final String? subtitle;
  final bool? favourite;
  final VoidCallback? onFavourite;

  Future<File> _sample() async {
    final text = sampleSentence(voice.language) ?? sampleText ?? voice.label;
    final said = await voices.speaker.speak(text, voice.id);
    final f = await VoiceSamplePlayer.tempFile('android.wav');
    return f.writeAsBytes(said.wav, flush: true);
  }

  @override
  Widget build(BuildContext context) {
    return VoiceTile(
      id: 'phone-voice-${voice.id}',
      name: name ?? voices.nameOf(voice),
      subtitle: subtitle,
      samples: samples,
      sampleKey: androidVoiceKey(voice.id),
      sample: _sample,
      selected: selected,
      onSelect: onSelect,
      favourite: favourite,
      onFavourite: onFavourite,
    );
  }
}

/// How one of Android's voices is written down among the favourites.
String androidVoiceKey(String id) => 'android/$id';

/// "Install or change voices": Android's own text-to-speech settings.
class PhoneVoiceSettingsTile extends StatelessWidget {
  const PhoneVoiceSettingsTile({super.key, required this.voices});
  final PhoneVoices voices;

  @override
  Widget build(BuildContext context) => ListTile(
    key: const Key('phone-voice-android-settings'),
    contentPadding: const EdgeInsets.symmetric(horizontal: Space.s9),
    title: const Text('Get more voices'),
    subtitle: const Text("In Android's text-to-speech settings"),
    trailing: const Icon(Icons.open_in_new_rounded),
    onTap: () => unawaited(voices.openSettings()),
  );
}
