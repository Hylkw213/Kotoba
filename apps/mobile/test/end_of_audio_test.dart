// At the end of a file or a book the player is no longer playing (#214):
// just_audio itself stays "playing" at ProcessingState.completed.
import 'package:flutter_test/flutter_test.dart';
import 'package:just_audio/just_audio.dart';
import 'package:kotoba_companion/player/audio_backend.dart';
import 'package:kotoba_companion/player/logic/stream_plan.dart';

import 'phone_voice_test.dart' show Prepared, Rig, settle, until;
import 'support/fake_player.dart';
import 'support/fake_speaker.dart';

// ignore: experimental_member_use
class _Clip extends StreamAudioSource {
  _Clip() : super(tag: 0);
  @override
  // ignore: experimental_member_use
  Future<StreamAudioResponse> request([int? start, int? end]) =>
      throw UnimplementedError();
}

void main() {
  test('a file: not playing at its end, and the player is paused', () async {
    final p = FakeAudioPlayer((_) => 3);
    final b = JustAudioBackend(player: p);
    addTearDown(b.dispose);
    final seen = <bool>[];
    final sub = b.playingStream.listen(seen.add);
    addTearDown(sub.cancel);
    await p.setAudioSources([_Clip()]);
    await b.play();
    await settle();
    p.advance(const Duration(seconds: 2));
    await settle();
    expect(seen.last, isTrue);
    p.advance(const Duration(seconds: 2));
    await settle();
    expect(p.processingState, ProcessingState.completed);
    expect(seen.last, isFalse);
    expect(p.playing, isFalse);
    // A seek after the end doesn't start playback by itself.
    await b.seek(Duration.zero);
    await settle();
    expect(seen.last, isFalse);
  });

  test(
    'a streamed book: not playing at its end; play starts it over',
    () async {
      final r = await Rig.open(Prepared({0, 1, 2, 3}), FakeSpeaker());
      await r.c.play();
      await until(() => r.tags.isNotEmpty);
      await r.playOn(20);
      expect(r.c.state, BackendState.completed);
      expect(r.c.playing, isFalse);
      expect(r.player.playing, isFalse);
      expect(r.backend.status, StreamStatus.ok);

      await r.c.play();
      await settle();
      expect(r.c.playing, isTrue);
      expect(r.c.positionMs, lessThan(1000));
      await r.playOn(1);
      expect(r.c.positionMs, greaterThan(500));
    },
  );

  test('a streamed book waiting for its next part still plays', () async {
    final inner = Prepared({0, 1})..online = true;
    final r = await Rig.open(inner, FakeSpeaker());
    await r.c.play();
    await until(() => r.tags.length == 2);
    await r.playOn(10);
    expect(r.c.playing, isTrue); // waiting for c2, not at the end
  });
}
