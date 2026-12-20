import 'dart:async';
import 'dart:io';

import 'package:flutter/material.dart';

import '../app.dart';
import '../phone_speaker.dart';
import '../player/audio_backend.dart';
import '../player/voice_sample_player.dart';
import '../state/phone_voices.dart';

/// Plays the samples of the phone's voices; tests put a fake here.
AudioBackend Function() phoneVoiceSampleBackend = JustAudioBackend.new;

/// One of Android's voices: a play button, its name and a pick-one marker.
class PhoneVoiceTile extends StatelessWidget {
  const PhoneVoiceTile({
    super.key,
    required this.voice,
    required this.voices,
    required this.samples,
    required this.selected,
    required this.onSelect,
    this.sampleText,
  });
  final AndroidVoice voice;
  final PhoneVoices voices;
  final VoiceSamplePlayer samples;
  final bool selected;
  final VoidCallback onSelect;

  /// Said in a language Kotoba has no sample sentence for.
  final String? sampleText;

  Future<File> _sample() async {
    final text = sampleSentence(voice.language) ?? sampleText ?? voice.label;
    final said = await voices.speaker.speak(text, voice.id);
    final f = await VoiceSamplePlayer.tempFile('android.wav');
    return f.writeAsBytes(said.wav, flush: true);
  }

  @override
  Widget build(BuildContext context) {
    final name = voices.nameOf(voice);
    return ListenableBuilder(
      listenable: samples,
      builder: (context, _) {
        final key = 'android/${voice.id}';
        final on = samples.playing == key;
        return ListTile(
          key: Key('phone-voice-${voice.id}'),
          contentPadding: const EdgeInsets.only(left: 12, right: 24),
          selected: selected,
          leading: IconButton(
            key: Key('phone-voice-play-${voice.id}'),
            tooltip: '${on ? 'Stop' : 'Play'} $name',
            icon: on && samples.loading
                ? const SizedBox.square(
                    dimension: 20,
                    child: CircularProgressIndicator(strokeWidth: 2),
                  )
                : Icon(on ? Icons.stop_rounded : Icons.play_arrow_rounded),
            onPressed: () {
              // The book that is playing stops while a sample speaks.
              final book = Deps.maybeOf(context)?.player?.current;
              if (book != null && book.playing) unawaited(book.pause());
              unawaited(samples.toggle(key, _sample));
            },
          ),
          title: Text(name),
          subtitle: samples.failed == key
              ? const Text("Couldn't play this voice")
              : null,
          trailing: Icon(
            selected
                ? Icons.radio_button_checked_rounded
                : Icons.radio_button_unchecked_rounded,
          ),
          onTap: onSelect,
        );
      },
    );
  }
}

/// "Install or change voices": Android's own text-to-speech settings.
class PhoneVoiceSettingsTile extends StatelessWidget {
  const PhoneVoiceSettingsTile({super.key, required this.voices});
  final PhoneVoices voices;

  @override
  Widget build(BuildContext context) => ListTile(
    key: const Key('phone-voice-android-settings'),
    contentPadding: const EdgeInsets.symmetric(horizontal: 24),
    title: const Text('Get more voices'),
    subtitle: const Text("In Android's text-to-speech settings"),
    trailing: const Icon(Icons.open_in_new_rounded),
    onTap: () => unawaited(voices.openSettings()),
  );
}
