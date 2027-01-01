// Back and forward are 15 seconds everywhere, and nothing skips a chapter.
import 'package:audio_service/audio_service.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:kotoba_companion/player/audio_handler.dart';
import 'package:kotoba_companion/player/skip_icon.dart';

import 'player_test.dart' show FakeBackend, makeController;

void main() {
  testWidgets('the icon shows 15 in the middle, never mirrored', (t) async {
    for (final fwd in [false, true]) {
      await t.pumpWidget(MaterialApp(home: SkipIcon(forward: fwd)));
      final flip = t.widget<Transform>(
        find.byKey(Key(fwd ? 'skip-icon-forward' : 'skip-icon-back')),
      );
      expect(flip.transform.storage[0], fwd ? -1.0 : 1.0);
      final arrow = t.getCenter(find.byIcon(Icons.replay_rounded));
      final number = t.getCenter(find.text('15'));
      expect((number.dx - arrow.dx).abs(), lessThan(1));
    }
  });

  testWidgets('the notification has back, play and forward only', (t) async {
    final c = await makeController(FakeBackend());
    expect(c.hasChapters, isTrue);
    final h = KotobaAudioHandler()..attach(c);
    final s = h.playbackState.value;
    expect(s.controls, [
      MediaControl.rewind,
      MediaControl.play,
      MediaControl.fastForward,
    ]);
    expect(s.androidCompactActionIndices, [0, 1, 2]);
    expect(s.systemActions, isNot(contains(MediaAction.skipToNext)));
    expect(s.systemActions, isNot(contains(MediaAction.skipToPrevious)));
    h.attach(null);
  });

  testWidgets("a headset's next and previous keys skip 15 s", (t) async {
    final b = FakeBackend();
    final c = await makeController(b);
    final h = KotobaAudioHandler()..attach(c);
    await h.click(MediaButton.next);
    expect(b.position, const Duration(seconds: 15));
    await h.click(MediaButton.previous);
    expect(b.position, Duration.zero);
    h.attach(null);
  });
}
