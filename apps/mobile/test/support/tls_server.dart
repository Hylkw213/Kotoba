import 'dart:convert';
import 'dart:io';

import 'package:crypto/crypto.dart';

bool get opensslAvailable {
  try {
    return Process.runSync('openssl', ['version']).exitCode == 0;
  } catch (_) {
    return false;
  }
}

const opensslSkip = 'openssl not installed; skipping TLS tests';

class TestCert {
  TestCert(this.dir, this.certPath, this.keyPath, this.fingerprint);
  final Directory dir;
  final String certPath;
  final String keyPath;
  final String fingerprint;

  /// Generates a throwaway self-signed cert in a temp dir.
  static TestCert generate() {
    final dir = Directory.systemTemp.createTempSync('kotoba-tls');
    final key = '${dir.path}/key.pem',
        cert = '${dir.path}/cert.pem',
        der = '${dir.path}/cert.der';
    final r = Process.runSync('openssl', [
      'req',
      '-x509',
      '-newkey',
      'ec',
      '-pkeyopt',
      'ec_paramgen_curve:prime256v1',
      '-nodes',
      '-keyout',
      key,
      '-out',
      cert,
      '-days',
      '2',
      '-subj',
      '/CN=Kotoba test',
    ]);
    if (r.exitCode != 0) throw StateError('openssl failed: ${r.stderr}');
    final d = Process.runSync('openssl', [
      'x509',
      '-in',
      cert,
      '-outform',
      'der',
      '-out',
      der,
    ]);
    if (d.exitCode != 0) throw StateError('openssl der failed');
    final fp = sha256.convert(File(der).readAsBytesSync()).toString();
    return TestCert(dir, cert, key, fp);
  }

  SecurityContext serverContext() => SecurityContext()
    ..useCertificateChain(certPath)
    ..usePrivateKey(keyPath);

  void dispose() => dir.deleteSync(recursive: true);
}

/// Fake of the desktop (v2 transport): it DIALS the phone's pool port, acts as
/// the TLS server on that socket, and feeds the bytes to a real plain
/// [HttpServer] on a loopback port (a byte-for-byte proxy), so the full HTTP
/// stack (keep-alive, chunking, Range, multipart) is exercised for real.
class FakeDesktop {
  FakeDesktop(this.server, this.cert);
  final HttpServer server;
  final TestCert cert;
  final List<String?> authHeaders = [];
  final List<String> paths = [];
  String desktopId = 'desk-1';

  /// The version it tells the phone; null leaves it out (0.2.0 or older).
  String? appVersion;

  /// An always-on server ([listen]) has one; null: 404s, like the desktop app.
  String? password;
  String serverName = 'Shelf';

  /// The body of the last POST /phone/v1/pair or login.
  Map<dynamic, dynamic>? pairBody;

  /// Makes GET /phone/v1/hello hang (a link that went silent).
  bool helloHang = false;
  String validBearer = 'dev1.sekret';
  List<int> exportBytes = List.generate(100000, (i) => i % 251);
  List<int> lastUpload = [];
  String? lastUploadContentType;

  /// null (normal) | 'hang' (no response) | 'stallBody' (headers + 1000 bytes,
  /// then silence) | 'badRange' (206 whose Content-Range start is wrong).
  String? downloadQuirk;
  String? timelineBody =
      '{"export_id":"e1","doc_id":"d1","duration_ms":1000,"chapters":[],"segments":[]}';

  /// Inbox items not yet acked (JSON maps as the wire carries them).
  final List<Map<String, dynamic>> inbox = [];
  final List<String> acked = [];
  int inboxPolls = 0;

  /// Status for POST .../delivered (204 normal, 404 gone, 501 old desktop).
  int deliveredStatus = 204;

  /// Makes GET .../download answer 410 Gone.
  bool downloadGone = false;

  /// Exports this phone started (the `exports` of GET /phone/v1/exports/running).
  final List<Map<String, dynamic>> running = [];

  /// false: GET /phone/v1/exports/running answers 404 (older desktop).
  bool runningSupported = true;

  /// Sends a book's parts compressed when asked (an older desktop doesn't).
  bool compresses = true;
  int chunkListBytes = 0;

  /// `POST /api/docs/d1/audio/bundle`: 'serve', or a 404 like an older
  /// desktop's proxy ('proxy404') / api ('api404'), or 'docGone'.
  String bundleMode = 'serve';

  /// GET /api/jobs/{id} bodies by job id.
  final Map<String, Map<String, dynamic>> jobs = {};

  /// Job id answered to POST /api/docs/{id}/exports.
  String nextExportId = 'e1';
  final List<String> cancelled = [];

  /// Distinct TLS connections that carried at least one request.
  int usedConnections = 0;
  int liveConnections = 0;
  int maxConcurrentRequests = 0;
  int _inFlight = 0;
  Duration downloadDelay = Duration.zero;

  /// Keep this many idle sockets dialed at the phone (replace used ones).
  int idleTarget = 0;

  /// Like the real desktop's `maxPerEndpoint`: never more than this many
  /// sockets open at the phone at once (null = no cap).
  int? maxSockets;

  /// Bodies of POST /api/docs/d1/synthesis/all.
  final List<String> synthesizeAllBodies = [];

  /// Delays GET /api/docs (to hold requests in flight together).
  Duration docsDelay = Duration.zero;

  bool get _atCap => maxSockets != null && liveConnections >= maxSockets!;
  int _dialPort = 0;
  bool _stopped = false;
  final List<Socket> _sockets = [];

  static Future<FakeDesktop> start(TestCert cert) async {
    final s = await HttpServer.bind(InternetAddress.loopbackIPv4, 0);
    final d = FakeDesktop(s, cert);
    s.listen(d._handle);
    return d;
  }

  /// Dials the phone once. Completes true when the phone accepted our cert
  /// (TLS handshake finished), false when the phone rejected it.
  Future<bool> dial(int port, {SecurityContext? context}) async {
    _dialPort = port;
    final raw = await Socket.connect(InternetAddress.loopbackIPv4, port);
    return _serve(raw, context);
  }

  ServerSocket? _listener;

  /// Listens like an always-on server. Returns the port.
  Future<int> listen([int port = 0]) async {
    final l = await ServerSocket.bind(InternetAddress.loopbackIPv4, port);
    _listener = l;
    l.listen((raw) => _serve(raw, null).ignore());
    return l.port;
  }

  /// As if it was turned off.
  Future<void> hangUp() async {
    await _listener?.close();
    _listener = null;
    for (final k in _sockets.toList()) {
      k.destroy();
    }
    _sockets.clear();
  }

  Future<bool> _serve(Socket raw, SecurityContext? context) async {
    SecureSocket tls;
    try {
      tls = await SecureSocket.secureServer(
        raw,
        context ?? cert.serverContext(),
      ).timeout(const Duration(seconds: 5));
    } catch (_) {
      raw.destroy();
      return false;
    }
    _sockets.add(tls);
    liveConnections++;
    final local = await Socket.connect(
      InternetAddress.loopbackIPv4,
      server.port,
    );
    _sockets.add(local);
    local.done.catchError((_) {});
    tls.done.catchError((_) {});
    var used = false;
    tls.listen(
      (data) {
        if (!used) {
          used = true;
          usedConnections++;
          if (idleTarget > 0 && !_stopped && !_atCap) {
            dial(_dialPort).catchError((_) => false);
          }
        }
        local.add(data);
      },
      onDone: () {
        liveConnections--;
        local.destroy();
        // Like the real desktop: an idle socket that closed is replaced.
        if ((!used || maxSockets != null) && idleTarget > 0 && !_stopped) {
          dial(_dialPort).catchError((_) => false);
        }
      },
      onError: (_) {
        local.destroy();
      },
    );
    local.listen(
      tls.add,
      onDone: () => tls.destroy(),
      onError: (_) => tls.destroy(),
    );
    return true;
  }

  /// Dial [n] idle sockets and keep that many available.
  Future<void> keepDialing(int port, {int n = 2}) async {
    idleTarget = n;
    for (var i = 0; i < n; i++) {
      await dial(port);
    }
  }

  Future<void> _handle(HttpRequest req) async {
    final auth = req.headers.value('authorization');
    _inFlight++;
    if (_inFlight > maxConcurrentRequests) maxConcurrentRequests = _inFlight;
    try {
      await _handle2(req, auth);
    } finally {
      _inFlight--;
    }
  }

  Future<void> _handle2(HttpRequest req, String? auth) async {
    authHeaders.add(auth);
    paths.add('${req.method} ${req.uri.path}');
    final res = req.response;
    Future<void> json(int code, Object body) async {
      res.statusCode = code;
      res.headers.contentType = ContentType.json;
      res.write(jsonEncode(body));
      await res.close();
    }

    if (req.uri.path == '/phone/v1/server') {
      if (password == null) return json(404, {'detail': 'Not found'});
      return json(200, {'desktop_id': desktopId, 'desktop_name': serverName});
    }
    if (req.uri.path == '/phone/v1/login') {
      pairBody = jsonDecode(await utf8.decoder.bind(req).join()) as Map;
      if (pairBody!['password'] != password) {
        return json(401, {'detail': 'Wrong password'});
      }
      return json(200, {
        'device_id': 'dev1',
        'device_secret': 'sekret',
        'desktop_id': desktopId,
        'desktop_name': serverName,
      });
    }
    if (req.uri.path == '/phone/v1/pair') {
      final body = jsonDecode(await utf8.decoder.bind(req).join()) as Map;
      pairBody = body;
      if (body['code'] == 'goodcode') {
        return json(200, {
          'device_id': 'dev1',
          'device_secret': 'sekret',
          'desktop_id': desktopId,
          'desktop_name': 'Test Desktop',
          'app_version': ?appVersion,
        });
      }
      return json(401, {'error': 'bad code'});
    }
    if (auth != 'Bearer $validBearer') {
      return json(401, {'error': 'unauthorized'});
    }
    switch ((req.method, req.uri.path)) {
      case ('DELETE', '/phone/v1/device'):
        return json(200, {});
      case ('GET', '/phone/v1/hello'):
        if (helloHang) await Future<void>.delayed(const Duration(seconds: 30));
        return json(200, {
          'desktop_id': desktopId,
          'desktop_name': 'Test Desktop',
          'api_version': 1,
          'app_version': ?appVersion,
        });
      case ('GET', '/phone/v1/inbox'):
        inboxPolls++;
        final waitS = int.tryParse(req.uri.queryParameters['wait'] ?? '') ?? 0;
        final until = DateTime.now().add(Duration(seconds: waitS));
        while (inbox.isEmpty && DateTime.now().isBefore(until) && !_stopped) {
          await Future<void>.delayed(const Duration(milliseconds: 50));
        }
        return json(200, {'items': List.of(inbox)});
      case ('POST', '/phone/v1/inbox/ack'):
        final body = jsonDecode(await utf8.decoder.bind(req).join()) as Map;
        final ids = [for (final i in body['ids'] as List) i.toString()];
        acked.addAll(ids);
        inbox.removeWhere((i) => ids.contains(i['id']));
        res.statusCode = 204;
        return res.close();
      case ('GET', '/phone/v1/exports/running'):
        if (!runningSupported) return json(404, {'detail': 'nope'});
        return json(200, {'exports': List.of(running)});
      case ('POST', '/api/docs/d1/exports'):
        return json(202, {'job_id': nextExportId});
      case ('GET', '/api/docs'):
        if (docsDelay > Duration.zero) await Future<void>.delayed(docsDelay);
        return json(200, [
          {
            'id': 'd1',
            'title': 'Moby Dick',
            'filename': 'moby.epub',
            'format': 'epub',
            'status': 'ready',
            'has_cover': false,
          },
        ]);
      case ('GET', '/api/docs/d1/chunks'):
        final data = utf8.encode(
          jsonEncode({
            'chunks': [
              for (var i = 0; i < 500; i++)
                {'id': 'c$i', 'index': i, 'text': 'Één zin, 日本語. $i'},
            ],
          }),
        );
        final packed =
            compresses &&
            req.headers.value('x-kotoba-accept-encoding') == 'gzip';
        final body = packed ? gzip.encode(data) : data;
        if (packed) res.headers.set('content-encoding', 'gzip');
        res.headers
          ..contentType = ContentType.json
          ..contentLength = body.length;
        chunkListBytes = body.length;
        res.add(body);
        return res.close();
      case ('POST', '/api/exports/e1/delivered'):
        if (deliveredStatus == 204) {
          res.statusCode = 204;
          return res.close();
        }
        return json(deliveredStatus, {'detail': 'no'});
      case ('GET', '/api/exports/e1/download'):
        if (downloadGone) return json(410, {'detail': 'gone'});
        if (downloadDelay > Duration.zero) {
          await Future<void>.delayed(downloadDelay);
        }
        final range = req.headers.value('range');
        var from = 0;
        if (range != null) {
          from = int.parse(
            RegExp(r'bytes=(\d+)-').firstMatch(range)!.group(1)!,
          );
        }
        res.headers.set('accept-ranges', 'bytes');
        if (downloadQuirk == 'hang') return; // never answers
        if (from >= exportBytes.length) {
          res.statusCode = 416;
          res.headers.set('content-range', 'bytes */${exportBytes.length}');
          return res.close();
        }
        if (downloadQuirk == 'stallBody') {
          res.headers.contentLength = exportBytes.length;
          res.add(exportBytes.sublist(0, 20000));
          await res.flush();
          return; // then silence
        }
        if (from > 0 && downloadQuirk == 'badRange') {
          res.statusCode = 206;
          res.headers.set(
            'content-range',
            'bytes ${from - 5}-${exportBytes.length - 1}/${exportBytes.length}',
          );
          final s = exportBytes.sublist(from - 5);
          res.headers.contentLength = s.length;
          res.add(s);
          return res.close();
        }
        if (from > 0) {
          res.statusCode = 206;
          res.headers.set(
            'content-range',
            'bytes $from-${exportBytes.length - 1}/${exportBytes.length}',
          );
        }
        final slice = exportBytes.sublist(from);
        res.headers.contentLength = slice.length;
        res.add(slice);
        return res.close();
      case ('POST', '/api/docs/d1/synthesis/all'):
        synthesizeAllBodies.add(await utf8.decoder.bind(req).join());
        return json(200, {'queued': true, 'added': true});
      case ('POST', '/api/docs/d1/audio/bundle'):
        switch (bundleMode) {
          case 'proxy404':
            return json(404, {'detail': 'Not found'});
          case 'api404':
            return json(404, {'detail': 'Not Found'});
          case 'docGone':
            return json(404, {'detail': "document 'd1' not found"});
        }
        final ids = [
          for (final i
              in (jsonDecode(await utf8.decoder.bind(req).join())
                      as Map)['chunk_ids']
                  as List)
            i as String,
        ];
        List<int> frame(Map<String, Object?> head, List<int> a, List<int> m) {
          final h = utf8.encode(
            jsonEncode({...head, 'audio': a.length, 'meta': m.length}),
          );
          return [
            (h.length >> 24) & 255,
            (h.length >> 16) & 255,
            (h.length >> 8) & 255,
            h.length & 255,
            ...h,
            ...a,
            ...m,
          ];
        }
        final wire = <int>[
          for (final (i, id) in ids.indexed)
            ...(i.isEven
                ? frame(
                    {'id': id, 'status': 'ready'},
                    List.filled(3000 + i, i),
                    utf8.encode('{"words":[]}'),
                  )
                : frame({'id': id, 'status': 'pending'}, const [], const [])),
        ];
        res.headers.contentType = ContentType.binary;
        for (var i = 0; i < wire.length; i += 777) {
          res.add(
            wire.sublist(i, i + 777 > wire.length ? wire.length : i + 777),
          );
          await res.flush();
        }
        return res.close();
      case ('GET', '/api/exports/e1/timeline'):
        if (timelineBody == null) return json(404, {'detail': 'none'});
        res.headers.contentType = ContentType.json;
        res.write(timelineBody);
        return res.close();
      case ('POST', '/api/docs'):
        lastUploadContentType = req.headers.contentType?.toString();
        final b = <int>[];
        await for (final c in req) {
          b.addAll(c);
        }
        lastUpload = b;
        return json(201, {
          'id': 'd2',
          'title': 'Uploaded',
          'filename': 'u.pdf',
          'status': 'extracting',
        });
    }
    final m = RegExp(r'^/api/jobs/([^/]+)$').firstMatch(req.uri.path);
    if (m != null && req.method == 'GET') {
      final j = jobs[m.group(1)];
      return j == null ? json(404, {'detail': 'no job'}) : json(200, j);
    }
    final c = RegExp(r'^/api/exports/([^/]+)/cancel$').firstMatch(req.uri.path);
    if (c != null && req.method == 'POST') {
      cancelled.add(c.group(1)!);
      return json(200, {'ok': true});
    }
    return json(404, {'detail': 'nope'});
  }

  Future<void> stop() async {
    _stopped = true;
    await _listener?.close();
    idleTarget = 0;
    for (final k in _sockets) {
      k.destroy();
    }
    await server.close(force: true);
  }
}
