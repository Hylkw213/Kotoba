// Android's real text-to-speech, on a phone or emulator:
//
//   flutter test integration_test/phone_voice_engine_test.dart -d <device>
//
// Needs an installed offline English voice; prints how fast it is.
import 'dart:io';

import 'package:flutter_test/flutter_test.dart';
import 'package:integration_test/integration_test.dart';
import 'package:kotoba_companion/phone_speaker.dart';
import 'package:kotoba_companion/player/logic/wav.dart';
import 'package:path_provider/path_provider.dart';

void main() {
  IntegrationTestWidgetsFlutterBinding.ensureInitialized();

  testWidgets('speaks sentences to memory, with word places', (tester) async {
    final speaker = PlatformPhoneSpeaker();
    final t0 = Stopwatch()..start();
    final found = await speaker.voices();
    // ignore: avoid_print
    print(
      'engine ${found.hasEngine}, ${found.voices.length} offline voices '
      'in ${t0.elapsedMilliseconds} ms, default ${found.defaultId}: '
      '${found.voices.map((v) => '${v.id} ${v.language} q${v.quality}').take(12).join(', ')}',
    );
    expect(found.hasEngine, isTrue);
    final en = found.voices.where((v) => v.language.startsWith('en')).toList();
    expect(en, isNotEmpty);
    for (final text in [
      'It was a bright cold day in April.',
      'The clocks were striking thirteen, and nobody in the street seemed to '
          'find that strange.',
      'Chapter one',
      'She said nothing; the rain went on falling, as it had all week, and the '
          'letters lay unopened on the table beside the window.',
    ]) {
      final t = Stopwatch()..start();
      final s = await speaker.speak(text, en.first.id);
      final ms = t.elapsedMilliseconds;
      final pcm = readWav(s.wav);
      // Quiet samples at the end: how long the engine pauses by itself.
      var quiet = 0;
      for (var i = pcm.data.length - 2; i >= 0; i -= 2) {
        final v = (pcm.data[i] | pcm.data[i + 1] << 8).toSigned(16);
        if (v.abs() > 200) break;
        quiet++;
      }
      // ignore: avoid_print
      print(
        '${text.length} chars: ${pcm.seconds.toStringAsFixed(2)} s of audio '
        'in $ms ms, ${pcm.rate} Hz x${pcm.channels}, '
        '${s.ranges.length} ranges, ends with '
        '${(quiet / pcm.rate).toStringAsFixed(2)} s quiet; '
        '${s.ranges.take(4).toList()}',
      );
      expect(pcm.seconds, greaterThan(0.3));
      expect(s.ranges, isNotEmpty);
      var last = -1;
      for (final r in s.ranges) {
        expect(text.substring(r.start, r.end), isNot(contains(' ')));
        expect(r.frame, greaterThan(last));
        expect(r.frame, lessThanOrEqualTo(pcm.frames));
        last = r.frame;
      }
    }
    // Nothing is left behind.
    final dir = Directory(
      '${(await getTemporaryDirectory()).path}/phone_voice',
    );
    expect(dir.listSync(), isEmpty);
  });

  testWidgets('a voice that is not there fails, and the engine goes on', (
    tester,
  ) async {
    final speaker = PlatformPhoneSpeaker();
    final en = (await speaker.voices()).voices.firstWhere(
      (v) => v.language.startsWith('en'),
    );
    await expectLater(
      speaker.speak('Hello.', 'no-such-voice'),
      throwsA(isA<SpeechFailed>().having((e) => e.voiceGone, 'gone', isTrue)),
    );
    expect((await speaker.speak('Hello.', en.id)).wav, isNotEmpty);
    await speaker.reset();
    expect((await speaker.speak('Hello.', en.id)).wav, isNotEmpty);
  });
}
