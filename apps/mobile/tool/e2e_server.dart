// ignore_for_file: avoid_print
// Plays the phone against an always-on server (issue #166), through the POC's
// "done when" list. It listens on 47800..47803 like the app does, and the
// server dials in (KOTOBA_PHONE_EXTRA_HOSTS when it runs on the same machine).
//
//   dart run tool/e2e_server.dart pair '<kotoba-pair:?...>' creds.json
//   dart run tool/e2e_server.dart find creds.json              pair as the app does: no code
//   dart run tool/e2e_server.dart open creds.json              let another phone pair
//   dart run tool/e2e_server.dart forget creds.json            unpair
//   dart run tool/e2e_server.dart book creds.json book.epub    add, prepare, play, download
//   dart run tool/e2e_server.dart back creds.json              reconnect, sync what was made offline
//
// Its pairing is kept in creds.json, so `back` can run after a restart of the
// server or a while without a connection.
import 'dart:convert';
import 'dart:io';

import 'package:kotoba_companion/protocol/bookmark.dart';
import 'package:kotoba_companion/protocol/kotoba_api.dart';
import 'package:kotoba_companion/protocol/models.dart';
import 'package:kotoba_companion/protocol/pair_uri.dart';
import 'package:kotoba_companion/protocol/reverse_pool.dart';
import 'package:kotoba_companion/protocol/server_finder.dart';

void ok(String what, Stopwatch t) => print(
  'PASS  $what (${(t.elapsedMilliseconds / 1000).toStringAsFixed(1)} s)',
);

Never fail(String what) {
  print('FAIL  $what');
  exit(1);
}

Future<ReversePool> connect(String fp) async {
  final t = Stopwatch()..start();
  final pool = ReversePool(fingerprint: fp);
  await pool.start();
  await pool.whenAvailable(const Duration(minutes: 5));
  ok('the server connected to the phone', t);
  return pool;
}

Future<void> main(List<String> args) async {
  if (args[0] == 'pair') {
    await pair(PairUri.parse(args[1]), File(args[2]));
    exit(0);
  }
  if (args[0] == 'find') {
    final t = Stopwatch()..start();
    final finder = ServerFinder();
    await finder.start();
    try {
      await finder.changes.first.timeout(const Duration(seconds: 40));
    } catch (_) {
      fail('no server found in 40 s');
    }
    ok('found ${finder.servers.map((s) => s.name).join(', ')}', t);
    await finder.stop();
    await pair(finder.servers.first, File(args[1]));
    exit(0);
  }
  final creds = File(args[1]);
  final c = jsonDecode(creds.readAsStringSync()) as Map<String, dynamic>;
  final api = KotobaApi(
    pool: await connect(c['fp'] as String),
    credentials: Credentials(c['id'] as String, c['secret'] as String),
  );
  print('INFO  ${(await api.hello()).desktopName}');
  if (args[0] == 'open') {
    await api.letAnotherPhonePair();
    print('PASS  open to another phone');
  } else if (args[0] == 'forget') {
    await api.unpairThisPhone();
    print('PASS  forgotten');
  } else if (args[0] == 'book') {
    c['doc'] = await book(api, File(args[2]));
    creds.writeAsStringSync(jsonEncode(c));
  } else {
    await back(api, c['doc'] as String);
  }
  exit(0);
}

Future<void> pair(PairUri p, File creds) async {
  final t = Stopwatch()..start();
  final pool = await connect(p.fp);
  final r = await KotobaApi(pool: pool).pair(p.code, 'Scripted phone');
  creds.writeAsStringSync(
    jsonEncode({'fp': p.fp, 'id': r.deviceId, 'secret': r.deviceSecret}),
  );
  ok('paired with ${r.desktopName}', t);
}

Future<String> book(KotobaApi api, File file) async {
  final t = Stopwatch()..start();
  var doc = await api.uploadDocument(file);
  while (doc.status != 'ready') {
    if (doc.status == 'failed' || t.elapsed.inMinutes > 10) {
      fail('read: ${doc.error}');
    }
    await Future<void>.delayed(const Duration(milliseconds: 500));
    doc = await api.getDoc(doc.id);
  }
  ok('added and read "${doc.title}"', t);

  t.reset();
  await api.synthesizeAll(doc.id);
  double? first;
  while (true) {
    final p = await api.synthesisProgress(doc.id);
    if (p.failed > 0) fail('${p.failed} parts failed');
    if (p.ready == 0 && t.elapsed.inMinutes >= 4) {
      fail('nothing prepared in 4 minutes');
    }
    if (p.ready > 0) first ??= t.elapsedMilliseconds / 1000;
    if (p.total > 0 && p.ready == p.total) break;
    if (t.elapsed.inMinutes > 60) fail('prepared ${p.ready} of ${p.total}');
    await Future<void>.delayed(const Duration(milliseconds: 500));
  }
  final wall = t.elapsedMilliseconds / 1000;
  ok('prepared, first part after ${first}s', t);

  t.reset();
  final job = await api.startExport(doc.id, 'm4b');
  while (true) {
    final j = await api.getJob(job);
    if (j.status == 'done') break;
    if (j.isFinished || t.elapsed.inMinutes > 10) {
      fail('export: ${j.status} ${j.message}');
    }
    await Future<void>.delayed(const Duration(milliseconds: 500));
  }
  final dir = Directory.systemTemp.createTempSync('kotoba-phone');
  final out = await api.download(job, File('${dir.path}/book.m4b'));
  ok('exported and downloaded, ${out.lengthSync() ~/ 1024} KB', t);

  final timeline = await api.timeline(job);
  if (timeline == null) fail('no timeline');
  await api.markDelivered(job); // the server may delete its copy now
  final audio = timeline.durationMs / 1000;
  print(
    'INFO  ${audio.round()} s of audio in ${wall.round()} s: '
    '${(audio / wall).toStringAsFixed(1)}x real time',
  );
  return doc.id;
}

// What the app does when it is home again: send the position and bookmarks
// made meanwhile, and read them back.
Future<void> back(KotobaApi api, String docId) async {
  final t = Stopwatch()..start();
  final chunks = await api.getChunks(docId);
  final at = chunks[chunks.length ~/ 2].firstSentenceId;
  await api.putPosition(docId, at, 1.5);
  final now = DateTime.now().toUtc().toIso8601String();
  final id = 'e2e-${DateTime.now().millisecondsSinceEpoch}';
  await api.putBookmark(
    PhoneBookmark(
      id: id,
      docId: docId,
      sentenceId: at,
      createdAt: now,
      updatedAt: now,
      note: 'offline',
    ),
  );
  final marks = await api.listBookmarks();
  if (!marks.any((b) => b.id == id && b.note == 'offline')) {
    fail('the bookmark is missing');
  }
  if ((await api.getDoc(docId)).toJson()['position_sentence_id'] != at) {
    fail('the position is missing');
  }
  ok('position and bookmark synced', t);
}
