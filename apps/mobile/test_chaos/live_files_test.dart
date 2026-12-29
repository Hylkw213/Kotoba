// These are tests too, only not in test/ as they need live_up.sh.
// ignore_for_file: invalid_use_of_visible_for_testing_member

import 'dart:io';
import 'dart:math';

import 'package:flutter_test/flutter_test.dart';
import 'package:kotoba_companion/state/app_state.dart';
import 'package:kotoba_companion/state/download_manager.dart';
import 'package:kotoba_companion/state/export_tracker.dart';

import 'live_rig.dart';

/// Whole audiobook files, over a link that goes silent instead of closing,
/// and stopped, killed or unpaired at every moment; then all of it in a
/// random order (SEED repeats one, ROUNDS). See live_up.sh.
void main() {
  TestWidgetsFlutterBinding.ensureInitialized();
  HttpOverrides.global = null;
  const t = Timeout(Duration(minutes: 8));
  Future<String> add(String f) => pcUpload(File('../../samples/$f'));
  Future<String> ready([String f = 'botchan-en.epub']) async {
    final id = await add(f);
    await pcPrepare(id);
    return id;
  }

  /// Started on the phone, followed by it.
  Future<String> asked(Phone p, String id, [String format = 'm4b']) async {
    final job = await p.app.api!.startExport(id, format);
    p.tracker.add(
      TrackedExport(
        jobId: job,
        docId: id,
        title: 'Book',
        format: format,
        startedAt: DateTime.now(),
      ),
    );
    return job;
  }

  Future<void> here(Phone p, String job, {int within = 60}) => until(
    () => p.dm.forExport(job) != null,
    'file here (${p.app.status.name} ${p.dm.active[job]?.status.name} ${p.dm.active[job]?.error} ${p.dm.active[job]?.errorDetails})',
    within: Duration(seconds: within),
  );

  /// The file on the phone is a whole one, with its timeline.
  void whole(Phone p, String job) {
    final d = p.dm.forExport(job)!;
    final f = File(d.path);
    expect(f.lengthSync(), d.sizeBytes);
    final probe = Process.runSync('ffprobe', [
      '-v', 'error', '-show_entries', 'format=duration', d.path, //
    ]);
    expect(probe.stderr, isEmpty);
    expect(probe.exitCode, 0);
    expect(d.timelinePath, isNotNull);
    expect(File('${d.path}.part').existsSync(), isFalse);
  }

  List<String> loose(Phone p) {
    final known = {for (final d in p.dm.downloads) d.exportId};
    return [
      for (final f in p.files().where((f) => f.startsWith('downloads/')))
        if (!known.contains(f.split('/')[1]) || f.endsWith('.part')) f,
    ];
  }

  for (final same in [true, false]) {
    test('30 the link goes silent during a file, '
        '${same ? 'and comes back' : 'only new connections work'}', () async {
      final p = await Phone.start(network: true);
      final id = await ready();
      p.wifi.rate = 600000;
      final job = await asked(p, id);
      await until(() => (p.dm.active[job]?.done ?? 0) > 200000, 'some of it');
      p.wifi.vanish();
      await secs(15);
      log('silent: ${p.app.status.name} ${p.dm.active[job]?.status.name}');
      p.wifi.appear(same: same);
      p.wifi.rate = 0;
      final w = Stopwatch()..start();
      await here(p, job, within: 90);
      log('here after ${w.elapsedMilliseconds} ms');
      await until(() => p.dm.pendingDelivered.isEmpty, 'delivered');
      whole(p, job);
      expect(w.elapsed.inSeconds, lessThan(45));
      await until(() => p.awake == 0, 'asleep');
    }, timeout: t);

    test('31 the link goes silent while the file is being made, '
        '${same ? 'and comes back' : 'only new connections work'}', () async {
      final p = await Phone.start(network: true);
      final id = await add('botchan-en.epub'); // nothing made yet
      final job = await asked(p, id);
      await until(
        () => (p.tracker.byJob(job)?.progress ?? 0) > 5,
        'being made',
        within: const Duration(seconds: 90),
      );
      p.wifi.vanish();
      await secs(12);
      p.wifi.appear(same: same);
      await p.connected();
      final at = p.tracker.byJob(job)?.progress;
      final w = Stopwatch()..start();
      await until(
        () => p.tracker.byJob(job)?.progress != at,
        'followed again (${p.tracker.byJob(job)?.status} $at)',
        within: const Duration(seconds: 60),
      );
      log('followed again after ${w.elapsedMilliseconds} ms');
      expect(w.elapsed.inSeconds, lessThan(20));
      await here(p, job, within: 150);
      whole(p, job);
    }, timeout: t);
  }

  test('32 stopped at every moment', () async {
    final p = await Phone.start();
    final id = await ready();
    for (final ms in [0, 5, 50, 300, 900, 1500, 2500]) {
      p.wifi.rate = 800000;
      final job = await asked(p, id);
      await until(
        () => p.dm.active.containsKey(job),
        'begun',
        within: const Duration(seconds: 60),
      );
      await secs(ms / 1000);
      final done = p.dm.active[job]?.done;
      p.tracker.cancelDownload(job);
      await until(
        () => !p.dm.active.containsKey(job),
        'gone after $ms ms',
        within: const Duration(seconds: 3),
      );
      p.wifi.rate = 0;
      log('stopped after $ms ms ($done bytes)');
      await secs(2);
      expect(p.dm.active, isEmpty);
      if (p.dm.forExport(job) == null) expect(loose(p), isEmpty);
    }
    await secs(25); // the computer's next looks, and the tracker's own try
    expect(p.dm.active, isEmpty);
    expect(p.tracker.exports, isEmpty);
    expect(loose(p), isEmpty);
    expect(p.awake, 0);
  }, timeout: t);

  test('33 the app killed at every step of a file', () async {
    final p = await Phone.start();
    final id = await ready();
    for (final ms in [0, 700, 1300, 1700, 1800, 1900, 2000, 2200]) {
      p.wifi.rate = 1500000;
      final w = Stopwatch()..start();
      final job = await asked(p, id);
      await until(
        () => p.dm.active.containsKey(job),
        'begun',
        within: const Duration(seconds: 60),
      );
      final begun = w.elapsedMilliseconds;
      await secs(ms / 1000);
      final had = p.files().where((f) => f.contains(job)).toList();
      await p.restartApp();
      p.wifi.rate = 0;
      await p.connected();
      final back = w.elapsedMilliseconds;
      await here(p, job);
      final came = w.elapsedMilliseconds;
      await until(() => p.dm.pendingDelivered.isEmpty, 'delivered');
      await until(
        () => p.dm.forExport(job)!.timelinePath != null,
        'timeline after $ms ms',
      );
      whole(p, job);
      log(
        'killed after $ms ms with ${had.map((f) => f.split('/').last)}: begun $begun, back $back, here $came',
      );
      await p.dm.delete(p.dm.forExport(job)!);
      await secs(1);
      expect(p.dm.downloads, isEmpty);
    }
    await secs(12);
    expect(p.dm.active, isEmpty);
    expect(p.dm.downloads, isEmpty);
    expect(p.tracker.exports, isEmpty);
    expect(loose(p), isEmpty);
  }, timeout: t);

  test('34 M4B, MP3 and some chapters of one book together', () async {
    final p = await Phone.start();
    final id = await ready();
    p.wifi.rate = 1500000;
    final m4b = await asked(p, id), mp3 = await asked(p, id, 'mp3');
    final chapters = [
      for (final c in (await pc('GET', '/api/docs/$id/text'))['chapters'])
        (c as Map)['id'] as String,
    ];
    final some = await p.app.api!.startExport(
      id,
      'm4b',
      chapterIds: chapters.take(1).toList(),
    );
    p.tracker.add(
      TrackedExport(
        jobId: some,
        docId: id,
        title: 'Book',
        format: 'm4b',
        startedAt: DateTime.now(),
        chapterIds: chapters.take(1).toList(),
      ),
    );
    for (final j in [m4b, mp3, some]) {
      await here(p, j, within: 90);
    }
    await until(() => p.tracker.exports.isEmpty, 'no rows left');
    await secs(3);
    for (final j in [m4b, mp3, some]) {
      whole(p, j);
    }
    expect(p.notes.shown, hasLength(3));
    expect(p.dm.bookFile(id), isNotNull);
    expect(p.dm.chaptersFile(id)!.exportId, some);
    expect(p.awake, 0);
  }, timeout: t);

  test('35 unpaired, and paired again, while a file comes in', () async {
    final p = await Phone.start();
    final id = await ready();
    p.wifi.rate = 300000;
    final job = await asked(p, id);
    await until(() => (p.dm.active[job]?.done ?? 0) > 100000, 'some of it');
    await p.app.forget();
    await until(
      () => p.dm.active[job]?.status == ActiveStatus.failed,
      'stopped',
      within: const Duration(seconds: 5),
    );
    expect(p.awake, 0);
    p.wifi.rate = 0;
    await p.stopDesk();
    await p.repair();
    await p.dm.retry(job);
    await here(p, job);
    await until(() => p.dm.pendingDelivered.isEmpty, 'delivered');
    whole(p, job);
  }, timeout: t);

  test('36 many short drops during a file', () async {
    final p = await Phone.start();
    final id = await ready();
    p.wifi.rate = 400000;
    final job = await asked(p, id);
    await until(() => p.dm.active.containsKey(job), 'begun');
    for (var i = 0; i < 12; i++) {
      await secs(0.3 + (i % 4) * 0.2);
      p.wifi.drop();
    }
    log(
      '${p.dm.active[job]?.status.name} ${p.dm.active[job]?.done} ${p.app.status.name}',
    );
    p.wifi.rate = 0;
    await here(p, job);
    await until(() => p.dm.pendingDelivered.isEmpty, 'delivered');
    whole(p, job);
  }, timeout: t);

  test('37 this phone taken off the computer during a file', () async {
    final p = await Phone.start();
    final id = await ready();
    p.wifi.rate = 300000;
    final job = await asked(p, id);
    await until(() => (p.dm.active[job]?.done ?? 0) > 100000, 'some of it');
    await p.stopDesk();
    File('${p.deskDir.path}/phone/devices.json').deleteSync();
    await p.startDesk();
    await until(
      () => p.app.status == ConnStatus.revoked,
      'revoked',
      within: const Duration(seconds: 40),
    );
    await until(
      () => p.dm.active[job]?.status == ActiveStatus.failed,
      'stopped',
      within: const Duration(seconds: 5),
    );
    expect(p.awake, 0);
  }, timeout: t);

  test('38 Kotoba on the computer restarts right after the file', () async {
    final p = await Phone.start();
    final id = await ready();
    p.dm.extrasRetry = const Duration(seconds: 2);
    p.wifi.rate = 1500000;
    final job = await asked(p, id);
    await until(
      () => p.files().any((f) => f.contains(job) && f.endsWith('.m4b')),
      'last byte',
      within: const Duration(seconds: 60),
    );
    p.pcApi.cut();
    await here(p, job);
    log('timeline ${p.dm.forExport(job)!.timelinePath}');
    await secs(3);
    await p.pcApi.restore();
    await until(
      () =>
          p.dm.forExport(job)!.timelinePath != null &&
          p.dm.pendingDelivered.isEmpty,
      'the rest of it',
    );
    whole(p, job);
  }, timeout: t);

  final first = int.parse(Platform.environment['SEED'] ?? '1');
  final rounds = int.parse(Platform.environment['ROUNDS'] ?? '1');
  for (var seed = first; seed < first + rounds; seed++) {
    test('files storm $seed', () async {
      final r = Random(seed);
      final p = await Phone.start(network: true);
      p.dm.extrasRetry = const Duration(seconds: 2);
      final ids = [
        await ready(),
        await ready('quixote-en.epub'),
        await ready('outline-images.epub'),
      ];
      final wanted = <String>{}, unwanted = <String>{};
      final did = <String>[];
      Future<void> steady() async {
        if (!p.wifi.up) await p.wifi.restore();
        if (p.wifi.silent) p.wifi.appear();
        if (!p.pcApi.up) await p.pcApi.restore();
      }

      for (var k = 0; k < 40; k++) {
        final what = r.nextInt(11);
        try {
          switch (what) {
            case 0 || 1 || 2:
              if (!p.app.isConnected || !p.pcApi.up || p.wifi.silent) break;
              final id = ids[r.nextInt(3)], f = r.nextBool() ? 'm4b' : 'mp3';
              final job = await asked(p, id, f);
              did.add('ask ${ids.indexOf(id)} $f $job');
              if (!unwanted.contains(job)) wanted.add(job);
            case 3:
              did.add('cut');
              if (p.wifi.up) p.wifi.cut();
              await secs(r.nextDouble() * 5);
              await p.wifi.restore();
            case 4:
              did.add('vanish');
              p.wifi.vanish();
              await secs(r.nextDouble() * 12);
              p.wifi.appear(same: r.nextBool());
            case 5:
              p.wifi.rate = [0, 200000, 800000, 2000000][r.nextInt(4)];
              did.add('rate ${p.wifi.rate}');
            case 6:
              did.add('app killed');
              await p.restartApp(closedFor: r.nextInt(3));
              p.dm.extrasRetry = const Duration(seconds: 2);
            case 7:
              did.add('api away');
              p.pcApi.cut();
              await secs(r.nextDouble() * 5);
              await p.pcApi.restore();
            case 8:
              final a = p.dm.active.keys.toList();
              if (a.isEmpty) break;
              final job = a[r.nextInt(a.length)];
              did.add('stop $job');
              p.tracker.cancelDownload(job);
              wanted.remove(job);
              unwanted.add(job);
            case 9:
              if (p.dm.downloads.isEmpty) break;
              final d = p.dm.downloads[r.nextInt(p.dm.downloads.length)];
              did.add('delete ${d.exportId}');
              await p.dm.delete(d);
              wanted.remove(d.exportId);
              unwanted.add(d.exportId);
            case 10:
              did.add('drops');
              for (var i = 0; i < 4; i++) {
                p.wifi.drop();
                await secs(0.2);
              }
          }
        } catch (e) {
          did.add('($e)');
        }
        await secs(r.nextDouble() * 2);
      }
      log(did.join(', '));
      p.wifi.rate = 0;
      await steady();
      await until(
        () => p.app.isConnected,
        'connected',
        within: const Duration(seconds: 90),
      );
      // What gave up says so, and Retry finishes it.
      for (final job in wanted) {
        await until(
          () {
            if (p.dm.active[job]?.status == ActiveStatus.failed) {
              log('$job failed: ${p.dm.active[job]!.errorDetails}');
              p.dm.retry(job);
            }
            return p.dm.forExport(job) != null;
          },
          '$job here (${p.dm.active[job]?.status.name}, tracked ${p.tracker.byJob(job)?.status}, refused ${p.dm.refused.contains(job)})',
          within: const Duration(seconds: 90),
        );
      }
      await secs(25); // the computer's next looks, the last extras
      await until(
        () => p.dm.active.isEmpty && p.tracker.exports.isEmpty,
        'nothing left (${p.dm.active.keys} ${[for (final e in p.tracker.exports) '${e.jobId} ${e.status}']})',
      );
      for (final job in wanted) {
        await until(
          () => p.dm.forExport(job)!.timelinePath != null,
          '$job timeline',
        );
        whole(p, job);
      }
      for (final job in unwanted) {
        expect(p.dm.forExport(job), isNull, reason: '$job is back');
      }
      expect(loose(p), isEmpty);
      await until(() => p.dm.pendingDelivered.isEmpty, 'delivered');
      log(
        'files ${wanted.length}, not wanted ${unwanted.length}, notes ${p.notes.shown.length}',
      );
    }, timeout: const Timeout(Duration(minutes: 9)));
  }
}
