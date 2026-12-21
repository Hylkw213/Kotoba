import 'package:flutter_test/flutter_test.dart';
import 'phone_voice_test.dart';
import 'support/fake_speaker.dart';

void main() {
  test('offline gap: back from the phone voice', () async {
    final inner = Prepared({0, 2, 3});
    final r = await Rig.open(inner, FakeSpeaker());
    await r.c.play();
    await until(() => r.tags.isNotEmpty);
    await r.playOn(4.5);
    await until(() => r.c.phoneVoice.inUse, 'phone');
    print('standsIn=${r.source.standsIn} chunk=${r.c.map!.locate(r.c.positionMs)!.segment.chunkId}');
    // into c2
    for (var i = 0; i < 40 && r.c.map!.locate(r.c.positionMs)!.segment.chunkId != 'c2'; i++) {
      await r.playOn(0.5);
    }
    await r.playOn(1);
    print('now ${r.c.map!.locate(r.c.positionMs)!.segment.chunkId} again=${await r.source.preparedAgain(2)}');
    await r.c.switchVoice(phone: false);
    await settle();
    await r.playOn(1);
    print('after: inUse=${r.c.phoneVoice.inUse} phone=${r.source.phone} chunk=${r.c.map!.locate(r.c.positionMs)!.segment.chunkId} tags=${r.tags}');
    expect(r.c.phoneVoice.inUse, isFalse);
  });
}
