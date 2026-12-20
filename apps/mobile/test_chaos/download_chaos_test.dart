// Chaos level 4 (phone side): a book download through a link that drops,
// times out, fills the phone's storage, changes the voice, flips between bundle and per-part
// requests, and an app that gets restarted mid-download; then the link
// recovers and the download must finish with every part saved intact.
//
// Not in `test/`, so plain `flutter test` leaves it out. Run:
//   flutter test test_chaos            (CHAOS_SEED / CHAOS_SEEDS env)
// Uses the fakes from test/chunk_download_test.dart.

import 'dart:io';
import 'dart:math';

import 'package:flutter_test/flutter_test.dart';
import 'package:kotoba_companion/state/chunk_downloader.dart';

import '../test/chunk_download_test.dart'
    show FakeDesktop, FullableStore, ch, cid, voiceByte;

void main() {
  final base = int.tryParse(Platform.environment['CHAOS_SEED'] ?? '') ?? 1;
  final n = int.tryParse(Platform.environment['CHAOS_SEEDS'] ?? '') ?? 30;

  for (var seed = base; seed < base + n; seed++) {
    test('download survives a flaky link, seed $seed', () async {
      final rng = Random(seed);
      final tmp = Directory.systemTemp.createTempSync('kotoba_chaos');
      final store = FullableStore(tmp);
      const parts = 30;
      final d = FakeDesktop(
        [for (var i = 0; i < parts; i++) ch(i)],
        ready: {
          for (var i = 0; i < parts; i++)
            if (rng.nextBool()) i,
        },
      )..bundles = rng.nextBool();
      final log = <String>[];

      BookDownloader make() => BookDownloader(
        docId: 'doc1',
        title: 'Book',
        store: store,
        api: () => d.down ? null : d,
        poll: const Duration(milliseconds: 15),
        pollMax: const Duration(milliseconds: 60),
        retry: const Duration(milliseconds: 15),
        storageRetry: const Duration(milliseconds: 30),
        batch: 1 + rng.nextInt(6),
        relook: const Duration(milliseconds: 50),
      );
      var b = make()..start();

      // The storm.
      for (var step = 0; step < 80; step++) {
        await Future<void>.delayed(Duration(milliseconds: rng.nextInt(25)));
        switch (rng.nextInt(10)) {
          case 0:
            d.down = !d.down;
            log.add('down=${d.down}');
            b.connectionChanged();
          case 1:
            d.timeouts += 1 + rng.nextInt(3);
            log.add('timeouts=${d.timeouts}');
          case 2:
            store.full = !store.full;
            log.add('full=${store.full}');
          case 3:
            d.bundles = !d.bundles;
            log.add('bundles=${d.bundles}');
          case 4:
          case 5:
            d.ready.add(rng.nextInt(parts));
          case 6:
            log.add('pause/resume');
            b.pause();
            await Future<void>.delayed(Duration(milliseconds: rng.nextInt(20)));
            b.resume();
          case 9:
            d.voice = const ['af', 'bf', 'cf'][rng.nextInt(3)];
            log.add('voice=${d.voice}');
          case 7:
            log.add('app restart');
            b.dispose();
            b = make();
            await b.restorePaused();
            b.start();
          default:
            break;
        }
      }

      // Whatever happened: every saved part is whole, and in the one voice
      // its chunk list says.
      final m = await store.manifest('doc1');
      if (m != null) {
        for (final id in await store.savedIds('doc1')) {
          final i = m.chunks.indexWhere((c) => c.id == id);
          final bytes = await store.readOpus('doc1', id);
          if (bytes == null) continue; // swapped just now
          final now = (await store.manifest('doc1'))!.voiceId;
          if (now != m.voiceId) break;
          expect(bytes.first, voiceByte(now, i), reason: 'seed $seed $log');
        }
      }

      // Calm: the link is back, there's room, everything is synthesized.
      d.down = false;
      d.timeouts = 0;
      store.full = false;
      d.ready.addAll(List.generate(parts, (i) => i));
      b.connectionChanged();
      final end = DateTime.now().add(const Duration(seconds: 20));
      while (!(b.isComplete && b.doc!.voiceId == d.voice) &&
          DateTime.now().isBefore(end)) {
        await Future<void>.delayed(const Duration(milliseconds: 20));
        // What the library list does for a book that was complete already.
        await b.voiceOnComputer('kokoro', d.voice);
      }
      final why = 'seed $seed, status ${b.status}, events $log';
      expect(b.isComplete, isTrue, reason: why);

      final saved = await store.savedIds('doc1');
      expect(saved, {for (var i = 0; i < parts; i++) cid(i)}, reason: why);
      for (var i = 0; i < parts; i++) {
        final opus = await store.readOpus('doc1', cid(i));
        expect(opus, isNotNull, reason: '${cid(i)} $why');
        expect(opus!.length, 1000, reason: '${cid(i)} $why');
        expect(
          opus.every((x) => x == voiceByte(d.voice, i)),
          isTrue,
          reason: '${cid(i)} has another part\'s bytes, $why',
        );
      }
      final temps = store
          .bookDir('doc1')
          .listSync(recursive: true)
          .where((f) => f.path.endsWith('.tmp'))
          .toList();
      expect(temps, isEmpty, reason: why);
      expect(await b.readManifest(), isNotNull, reason: why);

      await b.stop();
      b.dispose();
      await Future<void>.delayed(const Duration(milliseconds: 50));
      tmp.deleteSync(recursive: true);
    });
  }
}
