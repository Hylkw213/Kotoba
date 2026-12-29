import 'dart:io';
import 'dart:math';

import 'package:flutter_test/flutter_test.dart';
import 'package:kotoba_companion/state/chunk_downloader.dart';

import 'live_rig.dart';

/// live_storm_test.dart for books in parts only, with the computer changing
/// its mind all the time: another voice, another text, parts left out or not,
/// books deleted and brought back, Kotoba itself out of reach. Whatever
/// happens, a book that was whole keeps playing, a paused one stays paused,
/// and in the end every book is what the computer has. SEED, ROUNDS, STEPS.
void main() {
  TestWidgetsFlutterBinding.ensureInitialized();
  HttpOverrides.global = null;
  final env = Platform.environment;
  final first = int.parse(env['SEED'] ?? '1');
  final rounds = int.parse(env['ROUNDS'] ?? '1');
  final steps = int.parse(env['STEPS'] ?? '40');
  for (var seed = first; seed < first + rounds; seed++) {
    test('changes $seed', () async {
      final r = Random(seed);
      final p = await Phone.start();
      String story(int n, String place) => [
        for (var i = 0; i < n; i++)
          'Paragraph number $i tells what happened on day $i in $place. '
              'The boats left early, and ${i % 7} of them came back before the '
              'evening bell rang over the quiet water.',
      ].join('\n\n');
      Future<String> add(String name, int n) => pcUpload(
        File('${p.dir.path}/$name.txt')
          ..writeAsStringSync(story(n, '$name$seed')),
      );
      final ids = [
        await add('harbour', 90),
        await add('island', 40),
        await pcUpload(File('../../samples/paper.pdf')),
        await pcUpload(File('../../samples/outline-images.epub')),
        await add('mountain', 60),
      ];
      await pcPrepare(ids[0]);
      await pcPrepare(ids[1]);
      for (final i in ids) {
        await p.dm.startBook(await p.doc(i));
      }
      final wanted = {...ids}, paused = <String>{}, whole = <String>{};
      final off = <String>{}; // deleted on the computer
      final did = <String>[], bad = <String>[];

      Future<void> newText(String id) async {
        final f = Directory('${env['KOTOBA_LIVE_DATA']}/docs/$id')
            .listSync()
            .whereType<File>()
            .firstWhere((f) => f.path.endsWith('.txt'));
        final parts = f.readAsStringSync().split('\n\n');
        final at = r.nextInt(parts.length);
        parts[at] = r.nextBool()
            ? parts[at].replaceFirst(
                'The boats',
                'The ${'very ' * (1 + r.nextInt(4))}old boats',
              )
            : '${parts[at]} Nobody knew why.';
        f.writeAsStringSync(parts.join('\n\n'));
        await pc('POST', '/api/docs/$id/reextract');
        if (r.nextBool()) return; // the rest happens while it is being read
        await until(
          () async => (await pc('GET', '/api/docs/$id'))['status'] == 'ready',
          'read again',
        );
      }

      for (var k = 0; k < steps; k++) {
        final n = r.nextInt(ids.length), id = ids[n];
        try {
          switch (r.nextInt(14)) {
            case 0:
              did.add('cut');
              p.wifi.cut();
              await secs(r.nextDouble() * 3);
              await p.wifi.restore();
            case 1:
              p.wifi.rate = [0, 60000, 300000, 2000000][r.nextInt(4)];
              did.add('rate ${p.wifi.rate}');
            case 2:
              did.add('app killed');
              await p.restartApp(closedFor: r.nextInt(2));
            case 3:
              did.add('Kotoba away');
              p.pcApi.cut();
              await secs(r.nextDouble() * 4);
              await p.pcApi.restore();
            case 4:
              // (One that stopped by itself has no pause button.)
              if (!p.dm.books.containsKey(id) || p.dm.isPaused(id)) break;
              did.add('pause $n');
              await p.dm.pauseBook(id);
              paused.add(id);
            case 5:
              if (!p.dm.books.containsKey(id)) break;
              did.add('resume $n');
              await p.dm.resumeBook(id);
              paused.remove(id);
            case 6:
              did.add('delete $n');
              wanted.remove(id);
              whole.remove(id);
              paused.remove(id);
              await p.dm.removeFromPhone(id);
            case 7:
            case 8:
              if (off.contains(id)) break;
              did.add('download $n');
              final d = await p.doc(id);
              wanted.add(id);
              paused.remove(id);
              await p.dm.startBook(d);
            case 9:
              if (off.contains(id)) break;
              final v = r.nextBool() ? 'v1' : 'af_heart';
              did.add('voice $n $v');
              await pc('PATCH', '/api/docs/$id/settings', {'voice_id': v});
            case 10:
            case 11:
              if (off.contains(id) || n == 2 || n == 3) break;
              did.add('text $n');
              await newText(id);
            case 12:
              if (off.contains(ids[2])) break;
              final on = r.nextBool();
              did.add('references ${on ? 'out' : 'in'}');
              await pc('PATCH', '/api/docs/${ids[2]}/settings', {
                'skip_references': on,
              });
            case 13:
              if (off.remove(id)) {
                did.add('undelete $n');
                await pc('POST', '/api/docs/$id/restore');
              } else {
                did.add('delete on computer $n');
                await pc('DELETE', '/api/docs/$id');
                off.add(id);
              }
          }
        } catch (e) {
          did.add('($e)');
        }
        await secs(r.nextDouble());
        // As the library screen does now and then.
        if (r.nextInt(3) == 0 && p.app.isConnected) {
          did.add('look');
          try {
            await p.dm
                .noteLibrary(await p.app.api!.listDocs())
                .timeout(const Duration(seconds: 5));
          } catch (e) {
            did.add('(look: ${e.runtimeType})');
          }
        }
        for (final id in p.dm.books.keys) {
          final b = book(p, id), i = ids.indexOf(id);
          if (paused.contains(id) && !b.isComplete && !p.dm.isPaused(id)) {
            bad.add('step $k: $i no longer paused');
            paused.remove(id);
          }
          final m = await p.dm.chunkStore.manifest(id);
          final have = await p.dm.chunkStore.savedIds(id);
          final all =
              m != null &&
              m.playable.isNotEmpty &&
              m.playable.every((c) => have.contains(c.id));
          if (whole.contains(id) && !all) {
            bad.add('step $k: $i was whole, now ${have.length} parts');
            whole.remove(id);
          }
          // (The paper's references are left out or not in place.)
          if (b.isComplete && !b.newVoiceReady && all && i != 2) whole.add(id);
        }
      }
      log(did.join(', '));
      p.wifi.rate = 0;
      for (final id in off) {
        await pc('POST', '/api/docs/$id/restore');
      }
      await p.connected();
      for (final id in wanted) {
        if (paused.contains(id) || p.dm.isPaused(id)) {
          await p.dm.resumeBook(id);
        }
      }
      final end = DateTime.now().add(const Duration(seconds: 100));
      while (true) {
        await p.dm.noteLibrary(await p.app.api!.listDocs());
        await secs(1.5);
        final wrong = <String>[];
        for (final id in wanted) {
          final b = p.dm.books[id], i = ids.indexOf(id);
          if (b == null) {
            wrong.add('$i is not there');
          } else if (b.status != BookDownloadStatus.complete) {
            wrong.add(
              '$i ${b.status.name} ${b.progress.saved}/${b.progress.total} '
              'prep ${b.progress.preparing} replacing ${b.replacing}',
            );
          }
        }
        if (wrong.isEmpty) {
          for (final id in wanted) {
            for (final w in await p.wrong(id)) {
              wrong.add('${ids.indexOf(id)}: $w');
            }
          }
        }
        if (wrong.isEmpty) break;
        if (DateTime.now().isAfter(end)) {
          bad.addAll(wrong);
          break;
        }
      }
      for (final id in ids) {
        if (!wanted.contains(id) &&
            (p.dm.books.containsKey(id) ||
                p.files().any((f) => f.startsWith('chunks/$id')))) {
          bad.add('${ids.indexOf(id)} is back');
        }
      }
      bad.addAll([
        for (final f in p.files())
          if (f.endsWith('.tmp') || f.contains('--next') || f.contains('--old'))
            'left over: $f',
      ]);
      expect(bad, isEmpty);
      expect(p.dm.transferSlots.active, 0);
    }, timeout: const Timeout(Duration(minutes: 6)));
  }
}
