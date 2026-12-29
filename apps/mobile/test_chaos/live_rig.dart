// These are tests too, only not in test/ as they need live_up.sh.
// ignore_for_file: invalid_use_of_visible_for_testing_member

// The phone app's real download classes against a real computer side: the
// api (KOTOBA_LIVE_API, default port 18777) with a fake engine, both started
// by live_up.sh, and the desktop's phone service (live_desk.js), over the
// real TLS transport. Between them a relay plays the Wi-Fi: it can be cut or
// slowed. Not part of the normal test run; see live_up.sh.
import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'package:flutter_test/flutter_test.dart';
import 'package:kotoba_companion/platform.dart';
import 'package:kotoba_companion/protocol/models.dart';
import 'package:kotoba_companion/protocol/pair_uri.dart';
import 'package:kotoba_companion/state/app_state.dart';
import 'package:kotoba_companion/state/chunk_downloader.dart';
import 'package:kotoba_companion/state/download_manager.dart';
import 'package:kotoba_companion/state/export_tracker.dart';
import 'package:kotoba_companion/state/inbox_manager.dart';
import 'package:kotoba_companion/storage/chunk_store.dart';
import 'package:kotoba_companion/storage/stores.dart';
import 'package:shared_preferences/shared_preferences.dart';

/// Several rigs at once: each its own ports (see live_up.sh).
final phonePort = int.parse(
  Platform.environment['KOTOBA_LIVE_PHONE'] ?? '47911',
);
final apiPort = int.parse(Platform.environment['KOTOBA_LIVE_API'] ?? '18777');

/// Straight to the computer's api, as its own window would.
Future<dynamic> pc(String method, String path, [Object? body]) async {
  final c = HttpClient();
  try {
    final r = await c.openUrl(
      method,
      Uri.parse('http://127.0.0.1:$apiPort$path'),
    );
    if (body != null) {
      r.headers.contentType = ContentType.json;
      r.add(utf8.encode(jsonEncode(body)));
    }
    final res = await r.close();
    final t = await utf8.decodeStream(res);
    if (res.statusCode >= 400) {
      throw StateError('$method $path: ${res.statusCode} $t');
    }
    return t.isEmpty ? null : jsonDecode(t);
  } finally {
    c.close(force: true);
  }
}

Future<String> pcUpload(File f) async {
  final r = await Process.run('curl', [
    '-sf', '-F', 'file=@${f.path}', 'http://127.0.0.1:$apiPort/api/docs', //
  ]);
  final id = (jsonDecode(r.stdout as String) as Map)['id'] as String;
  await until(
    () async => (await pc('GET', '/api/docs/$id'))['status'] == 'ready',
    'extracted',
  );
  return id;
}

/// Makes all of the book's audio on the computer.
Future<void> pcPrepare(String id) async {
  await pc('POST', '/api/docs/$id/synthesis/all', {});
  await until(
    () async => (await pc('GET', '/api/docs/$id/synthesis'))['fraction'] == 1.0,
    'prepared',
  );
}

Future<void> until(
  FutureOr<bool> Function() f,
  String what, {
  Duration within = const Duration(seconds: 60),
}) async {
  final end = DateTime.now().add(within);
  while (!await f()) {
    if (DateTime.now().isAfter(end)) {
      throw TimeoutException('never: $what', within);
    }
    await Future<void>.delayed(const Duration(milliseconds: 50));
  }
}

Future<void> secs(num s) =>
    Future<void>.delayed(Duration(milliseconds: (s * 1000).round()));

class _Link {
  _Link(this.ends);

  /// Held while packets vanish.
  Completer<void>? gate;
  bool lost = false;
  final List<Socket> ends;
}

class Wifi {
  Wifi(this.target);
  int Function() target;
  ServerSocket? _srv;
  final _socks = <Socket>{};
  bool up = true;
  int get count => _socks.length;

  /// Bytes per second to the phone, 0: as fast as it goes.
  int rate = 0;
  int toPhone = 0;

  /// While up but silent, packets just vanish, as when walking out of
  /// reach: no connection is closed, and neither side is told.
  bool silent = false;
  final _links = <_Link>{};

  void vanish() {
    silent = true;
    for (final l in _links) {
      l.gate ??= Completer<void>();
    }
  }

  /// Packets get through again. The connections from before go on when
  /// [same]; else they stay silent for good (the phone got another address)
  /// and only new ones work.
  void appear({bool same = true}) {
    silent = false;
    for (final l in _links) {
      if (same && !l.lost) {
        l.gate?.complete();
        l.gate = null;
      } else {
        l.lost = true;
        // Both systems find out by themselves after a while (keepalive).
        Timer(const Duration(seconds: 15), () {
          for (final k in l.ends) {
            k.destroy();
          }
        });
      }
    }
  }

  int _port = 0;
  int get port => _port;
  Future<void> open(int port) async {
    _srv = await ServerSocket.bind(InternetAddress.loopbackIPv4, port);
    _port = _srv!.port;
    _srv!.listen((s) async {
      if (!up || target() == 0) return s.destroy();
      final Socket t;
      try {
        t = await Socket.connect(InternetAddress.loopbackIPv4, target());
      } catch (_) {
        return s.destroy();
      }
      final link = _Link([s, t]);
      if (silent) link.gate = Completer<void>();
      _links.add(link);
      _socks.addAll([s, t]);
      var ended = false;
      Future<void> dead() async {
        if (ended) return;
        ended = true;
        // The other side doesn't hear of it while nothing gets through.
        while (link.gate != null && _socks.contains(s)) {
          await link.gate!.future;
        }
        _links.remove(link);
        _socks.removeAll([s, t]);
        s.destroy();
        t.destroy();
      }

      s.done.catchError((_) {});
      t.done.catchError((_) {});
      Future<void> pump(Socket from, Socket to, {bool counts = false}) async {
        try {
          await for (final b in from) {
            while (link.gate != null) {
              await link.gate!.future;
            }
            to.add(b);
            if (!counts) continue;
            toPhone += b.length;
            if (rate > 0) {
              await Future<void>.delayed(
                Duration(microseconds: b.length * 1000000 ~/ rate),
              );
            }
          }
        } catch (_) {}
        await dead();
      }

      unawaited(pump(s, t, counts: true));
      unawaited(pump(t, s));
    });
  }

  void drop() {
    for (final s in [..._socks]) {
      s.destroy();
    }
    _socks.clear();
  }

  void cut() {
    up = false;
    unawaited(_srv?.close());
    drop();
  }

  Future<void> restore() async {
    up = true;
    await open(_port);
  }

  Future<void> close() async {
    drop();
    await _srv?.close();
  }
}

/// How many transfers hold the app awake; an app that is killed takes its
/// own along ([restartApp]).
class CountingKeepAlive implements KeepAlive {
  int users = 0;
  @override
  Future<void> begin(String text) async => users++;
  @override
  Future<void> update(String text) async {}
  @override
  Future<void> end() async => users--;
}

class Notes implements Notifier {
  final shown = <String>[];
  @override
  Future<void> show(String title, String body) async => shown.add(body);
}

/// The phone: one data folder and its settings, through app restarts.
class Phone {
  int get awake => keepAlive.users;
  late final Directory dir;
  late SharedPreferences prefs;
  final creds = MemoryCredentialStore();
  final keepAlive = CountingKeepAlive();
  late AppState app;
  late DownloadManager dm;
  late ExportTracker tracker;
  late InboxManager inbox;
  final notes = Notes();
  late Wifi wifi;

  /// Between the desktop's phone service and the api: cut, the phone still
  /// has the desktop, but no answers from Kotoba itself.
  late Wifi pcApi;
  Process? desk;
  late Directory deskDir;
  final deskLog = <String>[];

  /// With [network] the app checks every few seconds that the computer is
  /// still there, as on a real phone.
  bool network = false;

  static Future<Phone> start({bool network = false}) async {
    final p = Phone()..network = network;
    SharedPreferences.setMockInitialValues({});
    p.prefs = await SharedPreferences.getInstance();
    p.dir = Directory.systemTemp.createTempSync('kotoba-live');
    p.deskDir = Directory.systemTemp.createTempSync('kotoba-live-desk');
    p._boot();
    p.wifi = Wifi(() => p.app.listenPort ?? 0);
    await p.wifi.open(phonePort);
    p.pcApi = Wifi(() => apiPort);
    await p.pcApi.open(0);
    await p.app.init();
    final uri = await p.startDesk();
    await p.app.pair(PairUri.parse(uri));
    await p.connected();
    addTearDown(p.close);
    return p;
  }

  void _boot() {
    app = _App(
      desktopStore: DesktopStore(prefs),
      credentialStore: creds,
      ports: const [0],
      network: network ? _Lan() : null,
    );
    dm = _Dm(prefs: prefs, baseDir: dir, app: app, keepAlive: keepAlive);
    tracker = ExportTracker(
      prefs: prefs,
      app: app,
      downloads: dm,
      notifier: notes,
    );
    inbox = InboxManager(
      app: app,
      downloads: dm,
      notifier: notes,
      tracker: tracker,
    );
  }

  Future<String> startDesk() async {
    final d = desk = await Process.start('node', [
      '${Directory.current.path}/test_chaos/live_desk.js', //
      '${pcApi.port}', deskDir.path, '$phonePort',
    ]);
    d.stderr
        .transform(utf8.decoder)
        .transform(const LineSplitter())
        .listen(deskLog.add);
    final uri = Completer<String>();
    d.stdout.transform(utf8.decoder).transform(const LineSplitter()).listen((
      l,
    ) {
      if (!uri.isCompleted) {
        uri.complete((jsonDecode(l) as Map)['uri'] as String);
      }
    });
    return uri.future;
  }

  /// Pairs again after [AppState.forget] (with the desktop stopped).
  Future<void> repair() async {
    await app.pair(PairUri.parse(await startDesk()));
    await connected();
  }

  Future<void> stopDesk() async {
    desk?.kill(ProcessSignal.sigkill);
    await desk?.exitCode;
  }

  Future<void> connected() => until(
    () => app.isConnected,
    'connected',
    within: const Duration(seconds: 40),
  );

  /// The app is killed (nothing gets to finish) and opened again.
  Future<void> restartApp({num closedFor = 0}) async {
    _down();
    await secs(closedFor);
    _boot();
    await app.init();
  }

  bool inboxGone = false;

  void _down() {
    if (!inboxGone) inbox.dispose();
    inboxGone = false;
    tracker.dispose();
    (dm as _Dm).dead = true;
    dm.dispose();
    (app as _App).dead = true;
    app.dispose();
  }

  Future<void> close() async {
    _down();
    await stopDesk();
    await wifi.close();
    await pcApi.close();
    await secs(0.3);
    try {
      dir.deleteSync(recursive: true);
      deskDir.deleteSync(recursive: true);
    } catch (_) {}
  }

  Future<DocSummary> doc(String id) async => DocSummary.fromJson(
    (await pc('GET', '/api/docs/$id')) as Map<String, dynamic>,
  );

  List<String> files() => [
    for (final e in dir.listSync(recursive: true))
      if (e is File) e.path.substring(dir.path.length + 1),
  ]..sort();

  Future<void> complete(
    String id, {
    Duration within = const Duration(seconds: 90),
  }) => until(
    () => dm.books[id]?.isComplete ?? false,
    '$id complete: ${dm.books[id]?.status}',
    within: within,
  );

  /// What is wrong with a book that says it is complete.
  Future<List<String>> wrong(String id) async {
    final out = <String>[];
    final m = await dm.chunkStore.manifest(id);
    if (m == null) return ['no book.json'];
    final got = await pc('GET', '/api/docs/$id/chunks');
    final chunks = (got is Map ? got['chunks'] : got) as List;
    final want = {
      for (final c in chunks)
        if ((c as Map)['skipped'] != true) c['id'] as String: c,
    };
    final have = await dm.chunkStore.savedIds(id);
    final missing = want.keys.where((i) => !have.contains(i)).length;
    if (missing > 0) out.add('$missing of ${want.length} parts missing');
    final all = {for (final c in chunks) (c as Map)['id'] as String};
    final extra = have.where((i) => !all.contains(i)).length;
    if (extra > 0) out.add('$extra parts the computer has not');
    final d = await doc(id);
    if (m.engineId != d.engineId || m.voiceId != d.voiceId) {
      out.add('in voice ${m.voiceId}, not ${d.voiceId}');
    }
    // The sound of each part, by its length, and the text beside it. (The
    // pause after a part changes with what comes next: some 100 bytes.)
    var other = 0;
    for (final i in want.keys.where(have.contains)) {
      final a = await app.api!.chunkAudio(id, i, d.engineId!, d.voiceId!);
      final b = await dm.chunkStore.readOpus(id, i);
      if (a == null) out.add('$i is not ready on the computer');
      if (a != null && (a.length - b!.length).abs() > 400) {
        other++;
        final c = m.chunks.firstWhere((c) => c.id == i);
        log(
          '  $id $i: ${b.length} B here, ${a.length} there; '
          '${c.textHash} ${m.durations[i]} s, saved '
          '${dm.chunkStore.opusFile(id, i).statSync().modified}, there '
          '${jsonEncode((want[i] as Map)..remove('text'))}',
        );
      }
    }
    if (other > 0) out.add('$other parts sound different on the computer');
    final text = File(dm.chunkStore.textChunksPath(id));
    if (text.existsSync()) {
      String words(List<dynamic> l) =>
          [for (final c in l) '${(c as Map)['id']} ${c['text']}'].join('|');
      if (words(jsonDecode(text.readAsStringSync()) as List) != words(chunks)) {
        out.add(
          'the saved text is another one (text ${dm.books[id]!.textVersion}, '
          'computer ${d.textVersion})',
        );
      }
    }
    for (final i in have) {
      if (!isWholeOgg((await dm.chunkStore.readOpus(id, i))!)) {
        out.add('$i damaged');
      }
      if (m.durations[i] == null) out.add('$i has no duration');
    }
    for (final f in [
      dm.chunkStore.bookTextPath(id),
      dm.chunkStore.textChunksPath(id),
    ]) {
      if (!File(f).existsSync()) out.add('missing ${f.split('/').last}');
    }
    final tmp = files().where((f) => f.endsWith('.tmp')).toList();
    if (tmp.isNotEmpty) out.add('left over: $tmp');
    final b = dm.books[id]!;
    final size = await dm.chunkStore.sizeBytes(id);
    out.addAll([
      if (b.progress.saved != b.progress.total)
        'shows ${b.progress.saved}/${b.progress.total}',
    ]);
    log(
      '  $id: ${have.length} parts, shows ${b.progress.bytes} B, on disk $size B, status ${b.status.name}',
    );
    return out;
  }
}

BookDownloader book(Phone p, String id) => p.dm.books[id]!;

// ignore: avoid_print
void log(String s) => print(s);

/// Killed with the app: a file still coming in then has nobody to tell.
class _Dm extends DownloadManager {
  _Dm({
    required super.prefs,
    required super.baseDir,
    required super.app,
    super.keepAlive,
  });
  bool dead = false;
  @override
  void notifyListeners() {
    if (!dead) super.notifyListeners();
  }
}

/// The same, for a request still out to the computer.
class _App extends AppState {
  _App({
    required super.desktopStore,
    required super.credentialStore,
    super.ports,
    super.network,
  });
  bool dead = false;
  @override
  void notifyListeners() {
    if (!dead) super.notifyListeners();
  }
}

class _Lan implements NetworkWatcher {
  @override
  Future<bool> current() async => true;
  @override
  Stream<bool> get changes => const Stream.empty();
}
