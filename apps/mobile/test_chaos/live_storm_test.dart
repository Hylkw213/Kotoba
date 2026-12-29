import 'dart:io';
import 'dart:math';

import 'package:flutter_test/flutter_test.dart';
import 'package:kotoba_companion/state/chunk_downloader.dart';

import 'live_rig.dart';

/// Everything at once, in a random order (SEED repeats one); afterwards the
/// link is fine again and every book has to come out whole.
void main() {
  TestWidgetsFlutterBinding.ensureInitialized();
  HttpOverrides.global = null;
  final first = int.parse(Platform.environment['SEED'] ?? '1');
  final rounds = int.parse(Platform.environment['ROUNDS'] ?? '1');
  for (var seed = first; seed < first + rounds; seed++) {
    test('storm $seed', () async {
      final r = Random(seed);
      final p = await Phone.start();
      final ids = [
        for (final f in [
          'botchan-en.epub',
          'quixote-en.epub',
          'outline-images.epub',
          'paper.pdf',
          'outline.epub',
        ])
          await pcUpload(File('../../samples/$f')),
      ];
      await pcPrepare(ids[0]);
      await pcPrepare(ids[2]);
      final wanted = {...ids};
      for (final i in ids) {
        await p.dm.startBook(await p.doc(i));
      }
      final jobs = <String, String>{}; // job: its book
      final sinceFile = Stopwatch();
      final did = <String>[];
      for (var k = 0; k < 25; k++) {
        final id = ids[r.nextInt(ids.length)];
        final what = r.nextInt(9);
        try {
          switch (what) {
            case 0:
              did.add('cut');
              if (p.wifi.up) {
                p.wifi.cut();
                await secs(r.nextDouble() * 4);
                await p.wifi.restore();
              }
            case 1:
              p.wifi.rate = [0, 60000, 300000, 2000000][r.nextInt(4)];
              did.add('rate ${p.wifi.rate}');
            case 2:
              did.add('app killed');
              await p.restartApp(closedFor: r.nextInt(3));
            case 3:
              did.add('computer restarted');
              // A file made just before Kotoba closes isn't noticed (exportwatch.js
              // looks every 10 s): not what this is about.
              if (sinceFile.isRunning) {
                await until(() => sinceFile.elapsed.inSeconds > 12, 'noticed');
              }
              await p.stopDesk();
              await secs(r.nextDouble() * 2);
              await p.startDesk();
            case 4:
              did.add('pause ${ids.indexOf(id)}');
              if (p.dm.books.containsKey(id)) await p.dm.pauseBook(id);
            case 5:
              did.add('resume ${ids.indexOf(id)}');
              if (p.dm.books.containsKey(id)) await p.dm.resumeBook(id);
            case 6:
              did.add('delete ${ids.indexOf(id)}');
              await p.dm.removeFromPhone(id);
              wanted.remove(id);
              jobs.removeWhere((_, book) => book == id);
            case 7:
              if (!p.app.isConnected) break;
              did.add('download ${ids.indexOf(id)}');
              await p.dm.startBook(await p.doc(id));
              wanted.add(id);
            case 8:
              final f = ids[[0, 2][r.nextInt(2)]];
              did.add('file ${ids.indexOf(f)}');
              jobs[(await pc('POST', '/api/docs/$f/exports', {
                        'format': 'm4b',
                      }))['job_id']
                      as String] =
                  f;
              sinceFile
                ..reset()
                ..start();
          }
        } catch (e) {
          did.add('($e)');
        }
        await secs(r.nextDouble() * 1.5);
      }
      log(did.join(', '));
      p.wifi.rate = 0;
      await p.connected();
      for (final id in wanted) {
        if (p.dm.isPaused(id)) await p.dm.resumeBook(id);
      }
      for (final id in wanted) {
        var n = 0;
        await until(
          () {
            final b = p.dm.books[id];
            if (++n % 100 == 0) {
              log(
                'wait ${ids.indexOf(id)}: ${b?.status.name} ${b?.progress.saved}/${b?.progress.total} prep ${b?.progress.preparing} slots ${p.dm.transferSlots.active} app ${p.app.status.name} idle ${p.app.pool?.idleCount} leased ${p.app.pool?.leasedCount} files ${[for (final a in p.dm.active.values) '${a.status.name} ${a.done}']}',
              );
            }
            return b?.status == BookDownloadStatus.complete;
          },
          'whole ${ids.indexOf(id)} (${p.dm.books[id]?.status.name} ${p.dm.books[id]?.error})',
          within: const Duration(seconds: 90),
        );
      }
      await until(
        () => p.dm.active.isEmpty,
        'files done',
        within: const Duration(seconds: 60),
      );
      // A file still being made on the computer comes by itself later.
      await until(
        () => jobs.keys.every((j) => p.dm.forExport(j) != null),
        'every file here',
        within: const Duration(seconds: 90),
      );
      await secs(3); // the last extras
      await until(
        () => p.dm.active.isEmpty,
        'files done again',
        within: const Duration(seconds: 60),
      );
      final bad = <String>[];
      for (final id in wanted) {
        final w = await p.wrong(id);
        if (w.isNotEmpty) bad.add('${ids.indexOf(id)}: $w');
      }
      for (final id in ids) {
        if (!wanted.contains(id) && p.dm.books.containsKey(id)) {
          bad.add('${ids.indexOf(id)} is back');
        }
      }
      final loose = p
          .files()
          .where((f) => f.endsWith('.part') || f.endsWith('.tmp'))
          .toList();
      final whole = {for (final d in p.dm.downloads) d.exportId};
      final odd = [
        for (final f in p.files().where((f) => f.startsWith('downloads/')))
          if (!whole.contains(f.split('/')[1])) f,
      ];
      log(
        'files made ${jobs.length}, here ${whole.length}; slots ${p.dm.transferSlots.active}; loose $loose odd $odd',
      );
      expect(bad, isEmpty);
      expect(loose, isEmpty);
      expect(odd, isEmpty);
      expect(whole, containsAll(jobs.keys));
      expect(p.dm.transferSlots.active, 0);
    }, timeout: const Timeout(Duration(minutes: 8)));
  }
}
