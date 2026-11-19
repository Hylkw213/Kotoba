// ignore_for_file: avoid_print
// E2E for the v2 transport: this tool plays the phone (runs the pool, listens
// on 47800..47803) and a real desktop -- `apps/desktop/scripts/phone-dev-server.js`
// or the Electron app -- dials in to 127.0.0.1:<port>.
//
//   dart run tool/e2e_desktop.dart '<kotoba-pair:?v=2&...>' [book.pdf] [--subnet-host]
//
// `--subnet-host` only prints a reminder: to test with a desktop on another
// machine, make sure it can reach this machine's LAN IP on the printed port.
import 'dart:io';

import 'package:kotoba_companion/protocol/kotoba_api.dart';
import 'package:kotoba_companion/protocol/models.dart';
import 'package:kotoba_companion/protocol/pair_uri.dart';
import 'package:kotoba_companion/protocol/reverse_pool.dart';

var failures = 0;
void check(String name, bool ok, [Object? detail]) {
  if (!ok) failures++;
  print('${ok ? 'PASS' : 'FAIL'}  $name${detail != null ? '  -- $detail' : ''}');
}

Future<void> main(List<String> args) async {
  final rest = args.where((a) => !a.startsWith('--')).toList();
  final p = PairUri.parse(rest.first);
  check('parse uri', true, '${p.name} id=${p.id}');

  final pool = ReversePool(fingerprint: p.fp);
  final port = await pool.start();
  print('Listening on 0.0.0.0:$port. Start the desktop side now: '
      'apps/desktop/scripts/phone-dev-server.js dials 127.0.0.1:47800-47803 itself '
      '(see that script for its flags).');
  if (args.contains('--subnet-host')) {
    print('NOTE: a desktop on another machine must dial this phone/laptop LAN IP on port $port.');
  }
  try {
    await pool.whenAvailable(const Duration(minutes: 2));
  } catch (_) {
    check('desktop connected within 2 min', false);
    await pool.close();
    exit(1);
  }
  check('desktop connected (pinned TLS handshake ok)', true);

  // wrong code rejected (401), doesn't burn the real code (<5 attempts)
  final anon = KotobaApi(pool: pool);
  try {
    await anon.pair('wrong-code', 'e2e');
    check('bad code -> 401', false);
  } on ApiException catch (e) {
    check('bad code -> 401', e.status == 401, e.status);
  }

  final pr = await anon.pair(p.code, 'e2e-dart');
  check('pair', pr.desktopId == p.id, 'device=${pr.deviceId}');
  // code consumed
  try {
    await anon.pair(p.code, 'again');
    check('code single-use', false);
  } on ApiException catch (e) {
    check('code single-use', e.status == 401, e.status);
  }

  final creds = Credentials(pr.deviceId, pr.deviceSecret);
  final api = KotobaApi(pool: pool, credentials: creds);
  final hello = await api.hello();
  check('hello', hello.desktopId == p.id && hello.apiVersion == 1,
      '${hello.desktopName} v${hello.apiVersion}');

  // garbage bearer -> 401
  final bad = KotobaApi(pool: pool, credentials: const Credentials('nope', 'garbage'));
  try {
    await bad.hello();
    check('garbage bearer -> 401', false);
  } on ApiException catch (e) {
    check('garbage bearer -> 401', e.status == 401, e.status);
  }
  try {
    await bad.listDocs();
    check('garbage bearer on /api/docs -> 401', false);
  } on ApiException catch (e) {
    check('garbage bearer on /api/docs -> 401', e.status == 401, e.status);
  }
  // no auth at all
  try {
    await anon.listDocs();
    check('no bearer -> 401', false);
  } on ApiException catch (e) {
    check('no bearer -> 401', e.status == 401, e.status);
  }

  try {
    final items = await api.inbox(wait: 1);
    check('inbox long-poll answers', true, '${items.length} items');
  } catch (e) {
    check('inbox long-poll answers', false, e);
  }

  try {
    final docs = await api.listDocs();
    check('list docs', true, '${docs.length} docs');
  } catch (e) {
    check('list docs', false, e);
  }

  // upload
  final f = File(rest.length > 1 ? rest[1] : '../../samples/outline.pdf');
  DocSummary? doc;
  try {
    doc = await api.uploadDocument(f);
    check('upload', true, 'id=${doc.id} status=${doc.status} title=${doc.title}');
  } catch (e) {
    check('upload', false, e);
  }
  if (doc != null) {
    var d = doc;
    for (var i = 0; i < 90 && d.status != 'ready' && d.status != 'failed' && d.status != 'error'; i++) {
      await Future.delayed(const Duration(seconds: 1));
      d = await api.getDoc(doc.id);
    }
    check('doc extraction terminal', d.status == 'ready',
        'status=${d.status} error=${d.error}');
    final docs = await api.listDocs();
    check('doc in list', docs.any((x) => x.id == doc!.id));
    final c = await api.cover(doc.id);
    check('cover call ok', true, c == null ? 'none (404)' : '${c.length} bytes');
    final ex = await api.listExports(doc.id);
    check('exports empty', ex.isEmpty, ex.length);

    // export attempt
    try {
      final job = await api.startExport(doc.id, 'mp3');
      final j = await api.getJob(job);
      check('start export', true, 'job=$job status=${j.status}');
    } on ApiException catch (e) {
      print('INFO  start export api error ${e.status}: ${e.body}');
    } catch (e) {
      check('start export', false, e);
    }
  }

  // timeline 404
  try {
    final t = await api.timeline('bogus-id');
    check('timeline bogus -> null (404)', t == null);
  } catch (e) {
    check('timeline bogus -> null (404)', false, e);
  }

  anon.close();
  bad.close();
  api.close();
  await pool.close();
  print(failures == 0 ? 'ALL PASS' : '$failures FAILURES');
  exit(failures == 0 ? 0 : 1);
}
