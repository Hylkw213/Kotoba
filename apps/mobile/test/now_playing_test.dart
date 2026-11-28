import 'dart:async';

import 'package:flutter_test/flutter_test.dart';
import 'package:kotoba_companion/player/now_playing_reporter.dart';
import 'package:kotoba_companion/player/player_controller.dart';
import 'package:kotoba_companion/player/player_store.dart';
import 'package:kotoba_companion/protocol/kotoba_api.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'player_test.dart' show FakeBackend, download, timeline;

class NpApi extends KotobaApi {
  NpApi() : super();
  final calls = <String>[]; // 'PUT' / 'DELETE'
  final bodies = <Map<String, Object?>>[];
  Completer<void>? gate;
  bool fail = false;

  @override
  Future<void> putNowPlaying(Map<String, Object?> body) async {
    calls.add('PUT');
    bodies.add(body);
    await gate?.future;
    if (fail) throw StateError('boom');
  }

  @override
  Future<void> clearNowPlaying() async {
    calls.add('DELETE');
    await gate?.future;
  }
}

class FakeTimer implements Timer {
  FakeTimer(this.fire);
  final void Function(Timer) fire;
  bool cancelled = false;
  @override
  void cancel() => cancelled = true;
  @override
  bool get isActive => !cancelled;
  @override
  dynamic noSuchMethod(Invocation i) => super.noSuchMethod(i);
}

Future<void> settle() => Future<void>.delayed(Duration.zero);

void main() {
  late NpApi api;
  KotobaApi? connected;
  late List<FakeTimer> timers;
  late NowPlayingReporter reporter;
  late FakeBackend backend;
  late PlayerController c;

  String? phoneName;

  Future<void> setup({bool online = true}) async {
    api = NpApi();
    connected = online ? api : null;
    timers = [];
    reporter = NowPlayingReporter(
      api: () => connected,
      deviceName: () => phoneName,
      periodic: (d, tick) {
        final t = FakeTimer(tick);
        timers.add(t);
        return t;
      },
    );
    SharedPreferences.setMockInitialValues({});
    final store = PlayerStore(await SharedPreferences.getInstance());
    backend = FakeBackend();
    c = PlayerController(
      download: download,
      backend: backend,
      store: store,
      timeline: timeline,
      nowPlaying: reporter,
    );
    addTearDown(c.close);
    await c.init();
    await settle();
  }

  test('the phone name rides along (trimmed); absent when blank', () async {
    phoneName = "  Hylkw's A72 ";
    await setup();
    expect(api.bodies.single['device_name'], "Hylkw's A72");
    phoneName = '  ';
    await c.play();
    await settle();
    expect(api.bodies.last.containsKey('device_name'), false);
  });

  test(
    'book opened: paused state sent once with the contract fields',
    () async {
      await setup();
      expect(api.calls, ['PUT']);
      expect(api.bodies.single, {
        'doc_id': 'd1',
        'export_id': 'e1',
        'title': 'Moby Dick',
        'chapter_title': 'Intro',
        'playing': false,
        'position_ms': 0,
        'duration_ms': 30000,
        'speed': 1.0,
        'sentence_id': 's1',
        'offset_s': 0.0,
      });
      expect(timers, isEmpty);
    },
  );

  test('play, pause, seek, chapter change and speed each send', () async {
    await setup();
    api.calls.clear();
    await c.play();
    await settle();
    expect(api.calls, ['PUT']);
    expect(api.bodies.last['playing'], true);
    expect(timers.length, 1);

    await c.seekTo(12500);
    await settle();
    expect(api.bodies.last['position_ms'], 12500);
    expect(api.bodies.last['chapter_title'], 'Middle');

    await c.setSpeed(1.5);
    await settle();
    expect(api.bodies.last['speed'], 1.5);

    await c.pause();
    await settle();
    expect(api.bodies.last['playing'], false);
    expect(timers.single.cancelled, true);
    final n = api.calls.length;
    await settle();
    expect(api.calls.length, n, reason: 'no heartbeat while paused');
  });

  test('heartbeat resends while playing', () async {
    await setup();
    await c.play();
    await settle();
    final n = api.calls.length;
    backend.emitPosition(3000);
    await settle();
    timers.single.fire(timers.single);
    await settle();
    expect(api.calls.length, n + 1);
    expect(api.bodies.last['position_ms'], 3000);
    expect(api.bodies.last['playing'], true);
  });

  test('close sends DELETE', () async {
    await setup();
    await c.close();
    await settle();
    expect(api.calls.last, 'DELETE');
  });

  test('offline: nothing sent, no error; reconnect catches up', () async {
    await setup(online: false);
    await c.play();
    await c.seekTo(5000);
    await settle();
    expect(api.calls, isEmpty);
    connected = api;
    reporter.onConnected();
    await settle();
    expect(api.calls, ['PUT']);
    expect(api.bodies.single['position_ms'], 5000);
    expect(api.bodies.single['playing'], true);
  });

  test('re-send after a restart reports the real position, not a glitch '
      'sample the jump filter rejected', () async {
    await setup();
    await c.seekTo(934082);
    await c.play();
    await settle();
    backend.emitPosition(934500);
    backend.emitPosition(806382); // neighbouring chunk's position, glitch
    await c.pause();
    await settle();
    api.calls.clear();
    api.bodies.clear();
    reporter.onConnected(); // desktop restarted: forced re-send
    await settle();
    expect(api.bodies.single['position_ms'], 934500);
    expect(api.bodies.single['playing'], false);
  });

  test('coalesces: one in flight, latest state wins', () async {
    await setup();
    api.calls.clear();
    api.bodies.clear();
    api.gate = Completer<void>();
    await c.play(); // in flight (blocked)
    await settle();
    await c.seekTo(1000);
    await c.seekTo(2000);
    await c.setSpeed(2.0);
    await settle();
    expect(api.calls, ['PUT']);
    api.gate!.complete();
    await settle();
    await settle();
    expect(api.calls, ['PUT', 'PUT']);
    expect(api.bodies.last['position_ms'], 2000);
    expect(api.bodies.last['speed'], 2.0);
  });

  test('request failures are swallowed', () async {
    await setup();
    api.fail = true;
    await c.play();
    await settle();
    expect(c.error, isNull);
    api.fail = false;
    await c.pause();
    await settle();
    expect(api.bodies.last['playing'], false);
  });

  test('a book switch: the old controller closing does not clear', () async {
    await setup();
    reporter.report(Object(), () => null);
    await settle();
    api.calls.clear();
    await c.close(); // no longer the owner
    await settle();
    expect(api.calls, isEmpty);
  });
}
