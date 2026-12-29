// These are tests too, only not in test/ as they need live_up.sh.
// ignore_for_file: invalid_use_of_visible_for_testing_member

import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'package:flutter_test/flutter_test.dart';
import 'package:kotoba_companion/logic/download_text.dart';
import 'package:kotoba_companion/state/chunk_downloader.dart';
import 'package:kotoba_companion/state/export_tracker.dart';

import 'live_rig.dart';

const samples = '../../samples';
Future<String> add(String f) => pcUpload(File('$samples/$f'));

TrackedExport tracked(String job, String doc, String title) => TrackedExport(
  jobId: job,
  docId: doc,
  title: title,
  format: 'm4b',
  startedAt: DateTime.now(),
);

Future<T?> until2<T>(Future<T?> Function() f) async {
  T? v;
  await until(() async => (v = await f()) != null, 'value');
  return v;
}

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();
  HttpOverrides.global = null;
  const t = Timeout(Duration(minutes: 4));

  test('1 three books that are not prepared yet', () async {
    final p = await Phone.start();
    final ids = [
      await add('outline.epub'),
      await add('outline-images.epub'),
      await add('botchan-en.epub'),
    ];
    for (final i in ids) {
      await p.dm.startBook(await p.doc(i));
    }
    final seen = <String>{};
    for (final i in ids) {
      book(p, i).addListener(
        () => seen.add('${ids.indexOf(i)}:${p.dm.books[i]?.status.name}'),
      );
    }
    for (final i in ids) {
      await p.complete(i);
    }
    log('statuses seen: $seen');
    await secs(1);
    for (final i in ids) {
      expect(await p.wrong(i), isEmpty);
    }
    log(
      'queue after: ${((await pc('GET', '/api/generation'))['items'] as List).length}',
    );
  }, timeout: t);

  test('2 the whole book as a file after its parts', () async {
    final p = await Phone.start();
    final id = await add('outline-images.epub');
    await p.dm.startBook(await p.doc(id));
    await p.complete(id);
    final job = await p.app.api!.startExport(id, 'm4b');
    p.tracker.add(tracked(job, id, 'Book'));
    final states = <String>{};
    p.dm.addListener(() => states.add('${p.dm.active[job]?.status.name}'));
    await until(() => p.dm.forExport(job) != null, 'file here');
    await secs(2);
    final d = p.dm.forExport(job)!;
    log(
      'active: $states tracked: ${p.tracker.exports.length} notes: ${p.notes.shown}',
    );
    log(
      'file ${d.sizeBytes} timeline ${d.timelinePath != null}; parts ${book(p, id).bytesOnPhone}; both ${p.dm.bytesFor(id)}',
    );
    log(
      'on the computer: ${jsonEncode(((await pc('GET', '/api/docs/$id/exports')) as List).map((e) => [e['status'], e['file_present'], e['delivered_at'] != null]).toList())}',
    );
    expect(p.dm.downloads.length, 1);
  }, timeout: t);

  test('3 a couple of books, some fully made already', () async {
    final p = await Phone.start();
    final ids = [
      for (final f in [
        'outline.epub',
        'botchan-en.epub',
        'outline.pdf',
        'paper.pdf',
      ])
        await add(f),
    ];
    await pcPrepare(ids[0]);
    await pcPrepare(ids[1]);
    final w = Stopwatch()..start();
    for (final i in ids) {
      await p.dm.startBook(await p.doc(i));
    }
    final done = <int, int>{};
    await until(() {
      for (var k = 0; k < 4; k++) {
        final b = book(p, ids[k]);
        if (b.isComplete) done.putIfAbsent(k, () => w.elapsedMilliseconds);
      }
      return done.length == 4;
    }, 'all complete');
    log('ready ones 0,1; complete after ms: $done');
    await secs(1);
    for (final i in ids) {
      expect(await p.wrong(i), isEmpty);
    }
  }, timeout: t);

  test('4 cancel a file the computer sends', () async {
    final p = await Phone.start();
    final id = await add('botchan-en.epub');
    await pcPrepare(id);
    p.wifi.rate = 60000;
    // Exported on the computer: comes through the inbox.
    final job = await p.app.api!.startExport(id, 'm4b');
    await until(() => (p.dm.active[job]?.done ?? 0) > 0, 'coming in');
    // The x in Downloads.
    p.tracker.cancelDownload(job);
    await until(() => p.dm.active[job] == null, 'stopped');
    log('cancelled; waiting');
    var back = false;
    final w = Stopwatch()..start();
    while (w.elapsed.inSeconds < 15 && !back) {
      await secs(0.1);
      back = p.dm.active[job] != null;
    }
    log('came back by itself: $back after ${w.elapsedMilliseconds} ms');
    p.wifi.rate = 0;
    expect(back, isFalse);
  }, timeout: t);

  test('5 file deleted on the computer halfway leaves nothing', () async {
    final p = await Phone.start();
    final id = await add('botchan-en.epub');
    await pcPrepare(id);
    p.wifi.rate = 60000;
    final job = await p.app.api!.startExport(id, 'm4b');
    await until(() => (p.dm.active[job]?.done ?? 0) > 100000, 'coming in');
    p.wifi.cut();
    await pc('DELETE', '/api/exports/$job');
    await secs(6);
    p.wifi.rate = 0;
    await p.wifi.restore();
    await p.connected();
    await secs(12);
    log(
      'active ${p.dm.active.length} files ${p.files().where((f) => f.startsWith('downloads'))}',
    );
    expect(p.files().where((f) => f.endsWith('.part')), isEmpty);
  }, timeout: t);

  test('6 delete, and download again at once', () async {
    final p = await Phone.start();
    final id = await add('botchan-en.epub');
    await pcPrepare(id);
    final doc = await p.doc(id);
    var worse = 0;
    for (var k = 0; k < 6; k++) {
      await p.dm.startBook(doc);
      await p.complete(id);
      final del = p.dm.deleteBook(id);
      await Future<void>.delayed(Duration(milliseconds: k * 3));
      await p.dm.startBook(doc);
      await del;
      await until(() => p.dm.books[id]?.isComplete ?? false, 'complete again');
      await secs(1);
      final bad = await p.wrong(id);
      log('round $k: $bad');
      if (bad.isNotEmpty) worse++;
      await p.dm.deleteBook(id);
    }
    expect(worse, 0);
  }, timeout: t);

  test('7 connection lost right after the file', () async {
    final p = await Phone.start();
    final id = await add('outline-images.epub');
    await pcPrepare(id);
    p.wifi.rate = 100000;
    final job = await p.app.api!.startExport(id, 'm4b');
    final poll = Timer.periodic(const Duration(milliseconds: 1), (_) {
      final a = p.dm.active[job];
      if (a != null && a.total != null && a.done == a.total && p.wifi.up) {
        p.wifi.cut();
      }
    });
    await until(() => !p.wifi.up, 'cut');
    poll.cancel();
    p.wifi.rate = 0;
    await until(
      () => p.dm.forExport(job) != null,
      'file here',
      within: const Duration(seconds: 100),
    );
    log(
      'timeline: ${p.dm.forExport(job)!.timelinePath}, pending delivered ${p.dm.pendingDelivered}',
    );
    await p.wifi.restore();
    await p.connected();
    await secs(15);
    log(
      'later: timeline ${p.dm.forExport(job)!.timelinePath}; files ${p.files().where((f) => f.startsWith('downloads'))}',
    );
    final e =
        ((await pc('GET', '/api/docs/$id/exports')) as List).single as Map;
    log(
      'computer: present ${e['file_present']} delivered ${e['delivered_at']}',
    );
    expect(p.dm.forExport(job)!.timelinePath, isNotNull);
  }, timeout: t);

  test('8 pause while a look is under way', () async {
    final p = await Phone.start();
    final id = await add('quixote-en.epub');
    final doc = await p.doc(id);
    var bad = 0;
    for (final wait in [5, 30, 80, 150, 300, 700]) {
      await p.dm.startBook(doc);
      await Future<void>.delayed(Duration(milliseconds: wait));
      await p.dm.pauseBook(id);
      await secs(1.2);
      log(
        'paused after $wait ms: shows ${book(p, id).status.name} ${chunkProgressText(book(p, id).shown)}',
      );
      if (book(p, id).status != BookDownloadStatus.paused) bad++;
    }
    await p.dm.resumeBook(id);
    await p.complete(id);
    await secs(1);
    expect(await p.wrong(id), isEmpty);
    expect(bad, 0);
  }, timeout: t);

  // Replaces the book's file on the computer and reads it again, as an
  // update of Kotoba that reads a book better does.
  Future<void> newText(String id, String Function(String) change) async {
    final src = Directory(
      '${Platform.environment['KOTOBA_LIVE_DATA']}/docs/$id',
    ).listSync().whereType<File>().firstWhere((f) => f.path.endsWith('.txt'));
    src.writeAsStringSync(change(src.readAsStringSync()));
    await pc('POST', '/api/docs/$id/reextract');
    await until(
      () async => (await pc('GET', '/api/docs/$id'))['status'] == 'ready',
      'read again',
    );
  }

  String story(int n) => [
    for (var i = 0; i < n; i++)
      'Paragraph number $i tells what happened on day $i in the harbour town. '
          'The boats left early, and ${i % 7} of them came back before the evening bell rang over the quiet water.',
  ].join('\n\n');

  Future<String> addStory(Phone p, String name, int n) =>
      pcUpload(File('${p.dir.path}/$name.txt')..writeAsStringSync(story(n)));

  /// Parts on the phone whose audio isn't what the computer plays there now.
  Future<int> stale(Phone p, String id) async {
    final d = await p.doc(id);
    var n = 0;
    for (final c in await p.app.api!.getChunks(id)) {
      final a = await p.app.api!.chunkAudio(id, c.id, d.engineId!, d.voiceId!);
      final b = await p.dm.chunkStore.readOpus(id, c.id);
      if (a == null || b == null || a.length != b.length) n++;
    }
    return n;
  }

  test('9 the text changes while the book is halfway', () async {
    final p = await Phone.start();
    final id = await addStory(p, 'halfway', 120);
    await pcPrepare(id);
    p.wifi.rate = 300000;
    await p.dm.startBook(await p.doc(id));
    await until(() => book(p, id).progress.saved > 20, 'some');
    await p.dm.pauseBook(id);
    final before = book(p, id).progress.saved;
    // One paragraph is longer now; as many parts as there were.
    await newText(
      id,
      (t) => t.replaceFirst(
        'day 3 in the harbour town',
        'day 3 in the old and very windy harbour town by the grey northern sea',
      ),
    );
    await pcPrepare(id);
    p.wifi.rate = 0;
    await p.dm.resumeBook(id);
    await p.complete(id);
    await secs(1);
    log(
      'had $before before; wrong ${await p.wrong(id)}, parts with old audio: ${await stale(p, id)}',
    );
    expect(await stale(p, id), 0);
  }, timeout: t);

  test('10 the text changes after the book is on the phone', () async {
    final p = await Phone.start();
    final id = await addStory(p, 'after', 60);
    await pcPrepare(id);
    await p.dm.startBook(await p.doc(id));
    await p.complete(id);
    await secs(1);
    await newText(
      id,
      (t) =>
          'A new first paragraph that was missing before, because the old version lost it. It is long enough to be a part by itself, surely.\n\n$t',
    );
    await pcPrepare(id);
    await p.dm.noteLibrary([await p.doc(id)]);
    await secs(6);
    final text =
        jsonDecode(File(p.dm.chunkStore.bookTextPath(id)).readAsStringSync())
            as Map;
    final parts = File(p.dm.chunkStore.textChunksPath(id)).readAsStringSync();
    log(
      'phone text has the new paragraph: chapters ${jsonEncode(text).contains('new first')}, parts ${parts.contains('A new first')}',
    );
    log(
      'status ${book(p, id).status.name}; wrong ${await p.wrong(id)}; parts with old audio ${await stale(p, id)}',
    );
    expect(await stale(p, id), 0);
  }, timeout: t);

  test('11 "skip references" switched while it downloads', () async {
    final p = await Phone.start();
    final id = await add('paper.pdf');
    Future<int> playable() async =>
        (await p.app.api!.getChunks(id)).where((c) => !c.skipped).length;
    await pcPrepare(id);
    p.wifi.rate = 400000;
    await p.dm.startBook(await p.doc(id));
    await until(() => book(p, id).progress.saved > 10, 'some');
    log('playable ${await playable()}');
    await pc('PATCH', '/api/docs/$id/settings', {'skip_references': false});
    p.wifi.rate = 0;
    log('playable now ${await playable()}');
    await pcPrepare(id);
    await p.complete(id);
    await secs(2);
    final bad = await p.wrong(id);
    log('on the phone: $bad');
    expect(bad, isEmpty);
  }, timeout: t);

  test('12 stop and dismiss: is anything left on the phone', () async {
    final p = await Phone.start();
    final id = await add('botchan-en.epub');
    await pcPrepare(id);
    p.wifi.rate = 80000;
    p.dm.fileWait = const Duration(seconds: 1);
    final job = await p.app.api!.startExport(id, 'm4b');
    p.inbox.dispose(); // only the direct way
    p.inboxGone = true;
    final item = (await until2(
      () async => (await p.app.api!.listExports(
        id,
      )).where((e) => e.status == 'done').firstOrNull,
    ))!;
    final going = p.dm.start(await p.doc(id), item);
    await until(() => (p.dm.active[job]?.done ?? 0) > 60000, 'some of it');
    p.wifi.cut();
    await going;
    log('status ${p.dm.active[job]?.status.name}: ${p.dm.active[job]?.error}');
    p.dm.dismissFailed(job);
    await secs(0.5);
    log(
      'dismissed; files: ${p.files().where((f) => f.startsWith('downloads'))}, total shown ${p.dm.totalBytes}',
    );
    expect(p.files().where((f) => f.endsWith('.part')), isEmpty);
  }, timeout: t);

  test('13 remove a book while its file comes in', () async {
    final p = await Phone.start();
    final id = await add('botchan-en.epub');
    await pcPrepare(id);
    p.wifi.rate = 60000;
    final job = await p.app.api!.startExport(id, 'm4b');
    await until(() => (p.dm.active[job]?.done ?? 0) > 0, 'coming in');
    await p.dm.removeFromPhone(id);
    await secs(12);
    log(
      'active again: ${p.dm.active.keys}, in the Library: ${p.dm.library.contains(id)}',
    );
    p.wifi.rate = 0;
    expect(p.dm.library.contains(id), isFalse);
  }, timeout: t);

  test('14 the same book made again: two files', () async {
    final p = await Phone.start();
    final id = await add('outline-images.epub');
    await pcPrepare(id);
    for (final v in ['af_heart', 'v1']) {
      await pc('PATCH', '/api/docs/$id/settings', {'voice_id': v});
      final job = await p.app.api!.startExport(id, 'm4b');
      await until(() => p.dm.forExport(job) != null, 'file $v');
    }
    log(
      'files: ${[for (final d in p.dm.downloads) '${d.filename} ${d.sizeBytes}']} total ${p.dm.bytesFor(id)}',
    );
  }, timeout: t);

  test('15 a quick file made on the computer comes by itself', () async {
    final p = await Phone.start();
    final id = await add('outline-images.epub');
    await pcPrepare(id);
    await secs(2);
    final job =
        (await pc('POST', '/api/docs/$id/exports', {'format': 'm4b'}))['job_id']
            as String;
    await until(
      () => p.dm.forExport(job) != null,
      'file here',
      within: const Duration(seconds: 40),
    );
  }, timeout: t);

  test('16 app killed again and again', () async {
    final p = await Phone.start();
    final ids = [
      await add('botchan-en.epub'),
      await add('quixote-en.epub'),
      await add('outline.epub'),
    ];
    await pcPrepare(ids[0]);
    p.wifi.rate = 1500000;
    for (final i in ids) {
      await p.dm.startBook(await p.doc(i));
    }
    for (var k = 0; k < 6; k++) {
      await secs(0.4 + k * 0.5);
      final had = [
        for (final i in ids) (await p.dm.chunkStore.savedIds(i)).length,
      ];
      await p.restartApp(closedFor: k.isEven ? 0 : 2);
      final now = [
        for (final i in ids) (await p.dm.chunkStore.savedIds(i)).length,
      ];
      log('kill $k: had $had now $now');
    }
    p.wifi.rate = 0;
    for (final i in ids) {
      await p.complete(i);
    }
    await secs(1);
    for (final i in ids) {
      expect(await p.wrong(i), isEmpty);
    }
  }, timeout: t);

  test('17 computer restarted while several come in', () async {
    final p = await Phone.start();
    final ids = [
      for (final f in [
        'botchan-en.epub',
        'quixote-en.epub',
        'paper.pdf',
        'outline.pdf',
        'outline.epub',
        'outline-plain.epub',
      ])
        await add(f),
    ];
    await pcPrepare(ids[1]);
    p.wifi.rate = 800000;
    for (final i in ids) {
      await p.dm.startBook(await p.doc(i));
    }
    for (var k = 0; k < 3; k++) {
      await secs(2);
      await p.stopDesk();
      await secs(2);
      await p.startDesk();
    }
    p.wifi.rate = 0;
    for (final i in ids) {
      await p.complete(i);
    }
    await secs(1);
    for (final i in ids) {
      expect(await p.wrong(i), isEmpty);
    }
    expect(p.dm.transferSlots.active, 0);
  }, timeout: t);

  test('18 book deleted on the computer while it comes in', () async {
    final p = await Phone.start();
    final id = await add('botchan-en.epub');
    await pcPrepare(id);
    p.wifi.rate = 300000;
    await p.dm.startBook(await p.doc(id));
    await until(() => book(p, id).progress.saved > 10, 'some');
    await pc('DELETE', '/api/docs/$id');
    p.wifi.rate = 0;
    await until(() => book(p, id).goneFromComputer, 'stopped');
    log(
      'status ${book(p, id).status.name} error ${book(p, id).error} ${chunkProgressText(book(p, id).shown)}',
    );
  }, timeout: t);

  test('19 pausing books frees their turns', () async {
    final p = await Phone.start();
    final ids = <String>[];
    for (var i = 0; i < 6; i++) {
      final id = await add('outline-images.epub');
      ids.add(id);
    }
    for (final i in ids) {
      await pcPrepare(i);
    }
    p.wifi.rate = 100000;
    for (final i in ids) {
      await p.dm.startBook(await p.doc(i));
    }
    await secs(0.2);
    for (final i in ids.take(4)) {
      await p.dm.pauseBook(i);
    }
    p.wifi.rate = 0;
    final w = Stopwatch()..start();
    await p.complete(ids[4]);
    await p.complete(ids[5]);
    log(
      'the other two took ${w.elapsedMilliseconds} ms; paused: ${[for (final i in ids.take(4)) book(p, i).status.name]} slots ${p.dm.transferSlots.active}',
    );
    expect({for (final i in ids.take(4)) book(p, i).status.name}, {'paused'});
  }, timeout: t);

  test('20 whole books queued first: the queue empties', () async {
    final p = await Phone.start();
    final a = await add('outline-images.epub'), b = await add('outline.epub');
    await pcPrepare(a);
    // "Prepare before other books" with one that is made already.
    await p.app.api!.enqueue([a, b], position: 0);
    for (final i in [a, b]) {
      await p.dm.startBook(await p.doc(i));
    }
    await p.complete(a);
    await p.complete(b);
    await secs(3);
    final q = (await pc('GET', '/api/generation'))['items'] as List;
    log('queue: ${[for (final x in q) '${x['state']} ${x['fraction']}']}');
    expect([
      for (final x in q)
        if (x['doc_id'] == a || x['doc_id'] == b) x,
    ], isEmpty);
  }, timeout: t);
}
