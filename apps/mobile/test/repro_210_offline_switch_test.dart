import "dart:async";
import "dart:io";
import 'dart:typed_data';

import 'package:flutter_test/flutter_test.dart';
import 'package:kotoba_companion/protocol/models.dart';
import 'package:kotoba_companion/protocol/stream_source.dart';
import 'package:kotoba_companion/storage/chunk_store.dart';
import 'phone_voice_test.dart';
import 'support/fake_speaker.dart';

void main() {
  test('offline: back from the phone voice to the saved audio', () async {
    final speaker = FakeSpeaker();
    final tmp = Directory.systemTemp.createTempSync('k210');
    addTearDown(() => tmp.deleteSync(recursive: true));
    final store = ChunkStore(tmp);
    final chunks = Prepared({}).chunks;
    await store.writeManifest(BookManifest(
      docId: 'd1', title: 'Book', engineId: 'kokoro', voiceId: 'af_heart',
      chunks: chunks,
    ));
    for (final c in chunks) {
      await store.saveChunk('d1', c.id,
          opus: Uint8List.fromList([0x4f, c.index]), durationS: 4.0);
    }
    final doc = docAt(null);
    final store2 = ChunkStore(tmp);
    final inner = LocalFirstChunkSource(
      store: store2,
      docId: 'd1',
      remote: ApiChunkSource(api: () => null, doc: doc),
    );
    final r = await Rig.open(inner, speaker);
    await r.c.play();
    await until(() => r.tags.isNotEmpty);
    await r.playOn(1);
    expect(r.c.phoneVoice.inUse, isFalse);
    await r.c.switchVoice(phone: true);
    await until(() => r.c.phoneVoice.inUse, 'phone');
    await r.playOn(1);
    speaker.gate = Completer<void>();
    await r.playOn(1);
    final back = r.c.switchVoice(phone: false);
    await settle();
    speaker.gate!.complete();
    speaker.gate = null;
    await back;
    await until(() => r.tags.isNotEmpty);
    await settle();
    await r.playOn(2);
    print('inUse=${r.c.phoneVoice.inUse} phone=${r.source.phone} standsIn=${r.source.standsIn} tags=${r.tags}');
    expect(r.c.phoneVoice.inUse, isFalse);
  });
}
