import 'dart:io';

import 'package:flutter_test/flutter_test.dart';
import 'package:kotoba_companion/state/chunk_downloader.dart';

import 'live_rig.dart';

/// More of live_downloads_test.dart: the computer changing its mind.
void main() {
  TestWidgetsFlutterBinding.ensureInitialized();
  HttpOverrides.global = null;
  const t = Timeout(Duration(minutes: 4));
  Future<String> add(String f) => pcUpload(File('../../samples/$f'));
  Future<List<dynamic>> queue() async =>
      (await pc('GET', '/api/generation'))['items'] as List;

  test('21 Kotoba on the computer restarts during a file', () async {
    final p = await Phone.start();
    final id = await add('botchan-en.epub');
    await pcPrepare(id);
    p.wifi.rate = 1500000;
    final job = await p.app.api!.startExport(id, 'm4b');
    await until(
      () => (p.dm.active[job]?.done ?? 0) > 200000,
      'some of it',
      within: const Duration(minutes: 3),
    );
    p.pcApi.cut();
    await secs(8);
    expect(p.dm.active[job]?.status.name, 'running');
    log(
      'while down: ${p.dm.active[job]?.status.name} ${p.dm.active[job]?.error} app ${p.app.status.name}',
    );
    await p.pcApi.restore();
    p.wifi.rate = 0;
    await until(
      () => p.dm.forExport(job) != null,
      'file here',
      within: const Duration(seconds: 50),
    );
  }, timeout: t);

  test('22 Kotoba on the computer restarts during a book', () async {
    final p = await Phone.start();
    final id = await add('botchan-en.epub');
    await pcPrepare(id);
    p.wifi.rate = 1500000;
    await p.dm.startBook(await p.doc(id));
    await until(() => book(p, id).progress.saved > 10, 'some');
    p.pcApi.cut();
    await secs(12);
    log('while down: ${book(p, id).status.name} app ${p.app.status.name}');
    await p.pcApi.restore();
    p.wifi.rate = 0;
    final w = Stopwatch()..start();
    await p.complete(id);
    log('whole after ${w.elapsedMilliseconds} ms');
    await secs(1);
    expect(await p.wrong(id), isEmpty);
    expect(w.elapsed.inSeconds, lessThan(30));
  }, timeout: t);

  test('23 deleted on the computer, and undone', () async {
    final p = await Phone.start();
    final id = await add('botchan-en.epub');
    await pcPrepare(id);
    p.wifi.rate = 1500000;
    await p.dm.startBook(await p.doc(id));
    await until(() => book(p, id).progress.saved > 10, 'some');
    await pc('DELETE', '/api/docs/$id');
    p.wifi.rate = 0;
    await until(() => book(p, id).goneFromComputer, 'gone');
    await pc('POST', '/api/docs/$id/restore');
    await p.dm.noteLibrary(await p.app.api!.listDocs());
    await until(
      () => book(p, id).status == BookDownloadStatus.complete,
      'whole',
      within: const Duration(seconds: 30),
    );
    await secs(1);
    expect(await p.wrong(id), isEmpty);
  }, timeout: t);

  test(
    '24 the computer only prepares the rest, the phone wants it all',
    () async {
      final p = await Phone.start();
      final first = await add('quixote-en.epub'); // keeps the queue busy
      final id = await add('paper.pdf');
      final text = await pc('GET', '/api/docs/$id/chunks');
      final chunks = text['chunks'] as List;
      final at = (chunks[chunks.length * 3 ~/ 4]['sentence_ids'] as List).first;
      await pc('PUT', '/api/docs/$id/position', {
        'sentence_id': at,
        'offset_s': 0,
      });
      log(
        'position ${(await pc('GET', '/api/docs/$id'))['position_sentence_id']} want $at',
      );
      await pc('POST', '/api/generation/queue', {'doc_id': first});
      await pc('POST', '/api/generation/queue', {
        'doc_id': id,
        'from_position': true,
      });
      await p.dm.startBook(await p.doc(id));
      final w = Stopwatch()..start();
      await until(
        () => book(p, id).status == BookDownloadStatus.complete,
        'whole',
        within: const Duration(seconds: 100),
      );
      log('whole after ${w.elapsedMilliseconds} ms');
      await secs(1);
      expect(await p.wrong(id), isEmpty);
    },
    timeout: t,
  );

  test(
    '25 deleted from the phone while the computer is out of reach',
    () async {
      final p = await Phone.start();
      final a = await add('quixote-en.epub'), b = await add('botchan-en.epub');
      await p.dm.startBook(await p.doc(a));
      await p.dm.startBook(await p.doc(b));
      await until(() => book(p, b).queuedByPhone, 'queued');
      p.wifi.cut();
      await until(() => !p.app.isConnected, 'lost');
      await p.dm.deleteBook(b);
      await p.wifi.restore();
      await p.connected();
      await secs(3);
      final q = await queue();
      log('queue ${[for (final x in q) x['title']]}');
      expect(q.where((x) => x['doc_id'] == b), isEmpty);
      await p.complete(a);
    },
    timeout: t,
  );

  test('26 a file made just before Kotoba is closed', () async {
    final p = await Phone.start();
    final id = await add('outline-images.epub');
    await pcPrepare(id);
    await secs(11);
    final job =
        (await pc('POST', '/api/docs/$id/exports', {'format': 'm4b'}))['job_id']
            as String;
    await until(
      () async => (await pc('GET', '/api/jobs/$job'))['status'] == 'done',
      'made',
    );
    await p.stopDesk();
    await p.startDesk();
    await until(
      () => p.dm.forExport(job) != null,
      'file here',
      within: const Duration(seconds: 40),
    );
  }, timeout: t);

  test('27 another voice on the computer, halfway and after', () async {
    final p = await Phone.start();
    final id = await add('quixote-en.epub');
    const other = 'v1';
    await p.dm.startBook(await p.doc(id));
    await until(() => book(p, id).progress.saved > 20, 'some');
    await pc('PATCH', '/api/docs/$id/settings', {'voice_id': other});
    await p.complete(id);
    await secs(1);
    expect((await p.dm.chunkStore.manifest(id))!.voiceId, other);
    expect(await p.wrong(id), isEmpty);
    await pc('PATCH', '/api/docs/$id/settings', {'voice_id': 'af_heart'});
    await p.dm.noteLibrary(await p.app.api!.listDocs());
    await secs(2);
    await p.restartApp();
    await until(
      () async =>
          book(p, id).status == BookDownloadStatus.complete &&
          (await p.dm.chunkStore.manifest(id))?.voiceId == 'af_heart',
      'third',
      within: const Duration(seconds: 60),
    );
    await secs(1);
    expect(await p.wrong(id), isEmpty);
  }, timeout: t);

  test('28 sent to the phone while the computer is still making it', () async {
    final p = await Phone.start();
    final id = await add('botchan-en.epub');
    await pc('POST', '/api/generation/queue', {'doc_id': id});
    await until(
      () async =>
          ((await pc('GET', '/api/docs/$id/synthesis'))['fraction'] as num) >
          0.3,
      'some',
    );
    await pc('DELETE', '/api/generation/queue/$id');
    await p.dm.sendToPhone(await p.doc(id));
    await until(() => p.dm.sentAll(id), 'sent');
    final made = (await pc('GET', '/api/docs/$id/synthesis'))['ready'];
    log(
      'sent ${book(p, id).shown.saved}, made $made, queue ${(await queue()).length}',
    );
    expect(await queue(), isEmpty);
    await p.dm.resumeBook(id);
    await p.complete(id);
    await secs(1);
    expect(await p.wrong(id), isEmpty);
  }, timeout: t);
}
