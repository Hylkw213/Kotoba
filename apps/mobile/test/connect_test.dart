import 'dart:async';
import 'dart:convert';

import 'package:flutter/foundation.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:kotoba_companion/connect/connect_player.dart';
import 'package:kotoba_companion/connect/connect_service.dart';
import 'package:kotoba_companion/connect/models.dart';
import 'package:kotoba_companion/connect/sse_parser.dart';
import 'package:kotoba_companion/player/player_controller.dart';
import 'package:kotoba_companion/player/player_store.dart';
import 'package:kotoba_companion/protocol/kotoba_api.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'player_test.dart' show FakeBackend, download, timeline;

Future<void> settle() async {
  for (var i = 0; i < 5; i++) {
    await Future<void>.delayed(Duration.zero);
  }
}

class ConnApi extends KotobaApi {
  ConnApi() : super();
  final posted = <Map<String, Object?>>[];
  bool failPost = false;
  int opens = 0;
  final names = <String?>[];
  StreamController<SseEvent>? ctl;
  bool failOpen = false;

  @override
  Stream<SseEvent> remoteEvents({
    Duration idle = const Duration(seconds: 45),
    void Function(String comment)? onComment,
    void Function()? onOpen,
    String? deviceName,
  }) {
    opens++;
    names.add(deviceName);
    if (failOpen) return Stream.error(StateError('no'));
    final c = ctl = StreamController<SseEvent>();
    scheduleMicrotask(() => onOpen?.call());
    return c.stream;
  }

  @override
  Future<void> postDesktopCommand(Map<String, Object?> command) async {
    if (failPost) throw StateError('offline');
    posted.add(command);
  }

  void send(String event, Object? data) =>
      ctl!.add(SseEvent(event, jsonEncode(data)));
}

class FakePlayer implements ConnectPlayer {
  FakePlayer(this.make);
  final Future<PlayerController> Function(String docId) make;
  @override
  PlayerController? current;
  final opened = <String>[];
  bool closed = false;
  bool resumed = false;

  @override
  Future<PlayerController?> openDoc(String docId) async {
    opened.add(docId);
    return current = await make(docId);
  }

  @override
  Future<void> close() async {
    closed = true;
    await current?.pause();
    current = null;
  }

  @override
  Future<bool> resumeLast() async => resumed = true;
}

class Flag extends ChangeNotifier {
  void poke() => notifyListeners();
}

void main() {
  group('SseParser', () {
    test('events, comments, split chunks and CRLF', () {
      final pings = <String>[];
      final p = SseParser(onComment: pings.add);
      expect(p.add(': ping\n\nevent: comm'), isEmpty);
      final ev = p.add(
        'and\ndata: {"a":1}\n\nevent: x\r\ndata: 1\r\ndata: 2\r\n\r\n',
      );
      expect(ev.map((e) => '${e.event}|${e.data}'), [
        'command|{"a":1}',
        'x|1\n2',
      ]);
      expect(pings, ['ping']);
    });

    test('data-less events and unnamed events', () {
      final p = SseParser();
      final ev = p.add('event: nope\n\ndata: hi\n\n');
      expect(ev.single.event, 'message');
      expect(ev.single.data, 'hi');
    });

    test('parse over a byte stream', () async {
      final bytes = utf8.encode('event: command\ndata: {"action":"play"}\n\n');
      final out = await SseParser.parse(
        Stream.fromIterable([bytes.sublist(0, 7), bytes.sublist(7)]),
      ).toList();
      expect(out.single.event, 'command');
    });
  });

  test('models parse; unknown actions and null state are dropped', () {
    expect(RemoteCommand.fromJson({'action': 'dance'}), isNull);
    final c = RemoteCommand.fromJson({
      'id': '1',
      'action': 'open',
      'doc_id': 'd1',
      'sentence_id': 's2',
      'offset_s': 1,
      'autoplay': true,
    })!;
    expect(c.action, CommandAction.open);
    expect(c.offsetS, 1.0);
    expect(c.autoplay, true);
    expect(PlaybackState.fromJson(null), isNull);
    expect(PlaybackState.fromJson({'doc_id': null}), isNull);
    expect(
      PlaybackState.fromJson({'doc_id': 'd', 'position_ms': 5})!.positionMs,
      5,
    );
  });

  group('ConnectService', () {
    late ConnApi api;
    late bool online;
    late Flag conn;
    late FakePlayer player;
    late FakeBackend backend;
    late List<Duration> delays;
    late ConnectService svc;
    var now = DateTime(2026, 1, 1);

    Future<PlayerController> make(String docId) async {
      SharedPreferences.setMockInitialValues({});
      final store = PlayerStore(await SharedPreferences.getInstance());
      backend = FakeBackend();
      final c = PlayerController(
        download: download,
        backend: backend,
        store: store,
        timeline: timeline,
        onStartedPlaying: svc.phoneStartedPlaying,
      );
      addTearDown(c.close);
      await c.init();
      return c;
    }

    Future<void> up() async {
      svc.start();
      await settle();
    }

    setUp(() {
      api = ConnApi();
      online = true;
      conn = Flag();
      delays = [];
      now = DateTime(2026, 1, 1);
      player = FakePlayer((id) => make(id));
      svc = ConnectService(
        api: () => online ? api : null,
        isConnected: () => online,
        connectionChanges: conn,
        player: player,
        desktopName: () => 'Studio',
        delay: (d) async => delays.add(d),
        now: () => now,
      );
      addTearDown(svc.dispose);
    });

    test('opens the stream, keeps the desktop state, interpolates', () async {
      await up();
      expect(svc.streamUp, true);
      api.send('desktop_now_playing', {
        'doc_id': 'd1',
        'title': 'Moby',
        'playing': true,
        'position_ms': 10000,
        'duration_ms': 100000,
        'speed': 2.0,
      });
      await settle();
      expect(svc.hasDesktopSession, true);
      expect(svc.desktop!.title, 'Moby');
      now = now.add(const Duration(seconds: 3));
      expect(svc.desktopPositionMs(), 16000); // 3 s at 2x
      api.send('desktop_now_playing', null);
      await settle();
      expect(svc.desktop, isNull);
      expect(svc.hasDesktopSession, false);
    });

    group('active device', () {
      Future<void> desktop({required bool playing}) async {
        api.send('desktop_now_playing', {
          'doc_id': 'd1',
          'title': 'Moby',
          'playing': playing,
        });
        await settle();
      }

      test('no phone book: the desktop is active, playing or paused', () async {
        await up();
        expect(svc.desktopActive, false); // no session yet
        await desktop(playing: false);
        expect(svc.desktopActive, true);
        await desktop(playing: true);
        expect(svc.desktopActive, true);
      });

      test('desktop paused from the phone stays active until the phone '
          'plays', () async {
        await up();
        final c = player.current = await make('d1'); // paused phone book
        await desktop(playing: true);
        expect(svc.desktopActive, true);
        now = now.add(const Duration(seconds: 5));
        await desktop(playing: false); // paused from the bar
        expect(svc.desktopActive, true);
        now = now.add(const Duration(seconds: 5));
        await c.play(); // phone takes over
        expect(svc.desktopActive, false);
        await c.pause();
        expect(svc.desktopActive, false); // phone played last
        now = now.add(const Duration(seconds: 5));
        await desktop(playing: true); // desktop plays again
        await desktop(playing: false);
        expect(svc.desktopActive, true);
      });

      test('both paused, neither played: the phone stays active', () async {
        await up();
        player.current = await make('d1');
        await desktop(playing: false);
        expect(svc.desktopActive, false);
      });

      test('a stale playing report while the phone plays is ignored', () async {
        await up();
        final c = player.current = await make('d1');
        now = now.add(const Duration(seconds: 1));
        await c.play();
        now = now.add(const Duration(seconds: 1));
        await desktop(playing: true); // in flight before the pause arrived
        expect(svc.desktopActive, false);
        await c.pause();
        await desktop(playing: false);
        expect(svc.desktopActive, false);
      });
    });

    test('reconnects with doubling backoff, resets after an open', () async {
      api.failOpen = true;
      var n = 0;
      svc = ConnectService(
        api: () => n++ < 4 ? api : null,
        isConnected: () => true,
        player: player,
        backoffMin: const Duration(seconds: 1),
        backoffMax: const Duration(seconds: 4),
        delay: (d) async => delays.add(d),
      );
      addTearDown(svc.dispose);
      svc.start();
      await settle();
      expect(delays, [
        const Duration(seconds: 1),
        const Duration(seconds: 2),
        const Duration(seconds: 4),
        const Duration(seconds: 4), // capped
      ]);
    });

    test(
      'bookmarks.changed pulls once per burst; unknown events ignored',
      () async {
        var pulls = 0;
        svc = ConnectService(
          api: () => api,
          isConnected: () => true,
          player: player,
          bookmarkDebounce: const Duration(milliseconds: 20),
          onBookmarksChanged: () => pulls++,
          delay: (d) async => delays.add(d),
        );
        addTearDown(svc.dispose);
        svc.start();
        await settle();
        api.send('something.else', {'x': 1});
        api.send('bookmarks.changed', {'doc_id': 'd1', 'id': 'b1'});
        api.send('bookmarks.changed', {'doc_id': 'd1', 'id': 'b2'});
        api.send('bookmarks.changed', {'doc_id': 'd1', 'id': 'b3'});
        await settle();
        expect(pulls, 0); // still debouncing
        await Future<void>.delayed(const Duration(milliseconds: 60));
        expect(pulls, 1);
      },
    );

    test('learning turned on or off on the computer is told', () async {
      var told = 0;
      svc = ConnectService(
        api: () => api,
        isConnected: () => true,
        player: player,
        onLearningChanged: () => told++,
        delay: (d) async => delays.add(d),
      );
      addTearDown(svc.dispose);
      svc.start();
      await settle();
      api.send('doc.learning', {'doc_id': 'd1', 'learning': true});
      await settle();
      expect(told, 1);
    });

    test('doc.position from the computer reloads the library, throttled; '
        "the phone's own pushes are skipped (#246)", () async {
      var reloads = 0;
      svc = ConnectService(
        api: () => api,
        isConnected: () => true,
        player: player,
        ownDeviceId: () => 'me',
        onPositionChanged: () => reloads++,
        positionThrottle: const Duration(milliseconds: 40),
        delay: (d) async => delays.add(d),
      );
      addTearDown(svc.dispose);
      svc.start();
      await settle();
      api.send('doc.position', {'doc_id': 'd1', 'device_id': 'me'});
      await settle();
      expect(reloads, 0); // this phone's own place
      api.send('doc.position', {'doc_id': 'd1', 'device_id': null});
      await settle();
      expect(reloads, 1); // the first one at once
      api.send('doc.position', {'doc_id': 'd1'});
      api.send('doc.position', {'doc_id': 'd1', 'device_id': 'other-phone'});
      await settle();
      expect(reloads, 1); // a burst waits for the throttle
      await Future<void>.delayed(const Duration(milliseconds: 60));
      expect(reloads, 2); // then once for all of it
      await Future<void>.delayed(const Duration(milliseconds: 60));
      expect(reloads, 2);
    });

    test('a dropped stream reconnects and clears the stale state', () async {
      await up();
      api.send('desktop_now_playing', {'doc_id': 'd1', 'playing': true});
      await settle();
      expect(svc.desktop, isNotNull);
      await api.ctl!.close();
      await settle();
      expect(api.opens, 2);
      expect(delays, [const Duration(seconds: 1)]);
    });

    test('closes the stream when the connection goes away', () async {
      await up();
      online = false;
      conn.poke();
      await settle();
      expect(api.ctl!.hasListener, false);
      expect(svc.streamUp, false);
      online = true;
      conn.poke();
      await settle();
      expect(api.opens, 2);
      expect(svc.streamUp, true);
    });

    test(
      're-sends state when the stream opens and after any command',
      () async {
        var resends = 0;
        svc = ConnectService(
          api: () => api,
          isConnected: () => true,
          player: player,
          deviceName: () => "Hylkw's A72",
          resendState: () => resends++,
          delay: (d) async => delays.add(d),
        );
        addTearDown(svc.dispose);
        svc.start();
        await settle();
        expect(resends, 1);
        expect(api.names, ["Hylkw's A72"]);
        player.current = await make('d1');
        api.send('command', {'id': 'p', 'action': 'pause'}); // already paused
        await settle();
        expect(resends, 2);
      },
    );

    test('commands drive the player', () async {
      await up();
      final c = await make('d1');
      player.current = c;
      Future<void> cmd(Map<String, Object?> m) async {
        api.send('command', m);
        await settle();
      }

      await cmd({'id': '1', 'action': 'play'});
      expect(backend.playing, true);
      await cmd({'id': '2', 'action': 'pause'});
      expect(backend.playing, false);
      await cmd({'id': '3', 'action': 'toggle'});
      expect(backend.playing, true);
      await cmd({'id': '4', 'action': 'seek', 'position_ms': 12000});
      expect(c.positionMs, 12000);
      await cmd({'id': '5', 'action': 'skip', 'delta_ms': -5000});
      expect(c.positionMs, 7000);
      await cmd({'id': '6', 'action': 'chapter', 'delta': 1});
      expect(c.positionMs, 10000);
      await cmd({'id': '7', 'action': 'speed', 'speed': 1.5});
      expect(backend.speed, 1.5);
      await cmd({'id': '8', 'action': 'stop'});
      expect(player.closed, true);
      expect(backend.playing, false);
    });

    test('a replayed command id runs once; junk is ignored', () async {
      await up();
      final c = player.current = await make('d1');
      api.send('command', {'id': 'x', 'action': 'skip', 'delta_ms': 1000});
      api.send('command', {'id': 'x', 'action': 'skip', 'delta_ms': 1000});
      api.ctl!.add(const SseEvent('command', 'not json'));
      api.send('command', {'action': 'warp'});
      await settle();
      expect(c.positionMs, 1000);
    });

    test('play with nothing loaded resumes the last book', () async {
      await up();
      api.send('command', {'id': 'p', 'action': 'play'});
      await settle();
      expect(player.resumed, true);
    });

    test('open: loads the doc at the sentence and autoplays', () async {
      await up();
      api.send('command', {
        'id': 'o',
        'action': 'open',
        'doc_id': 'd1',
        'sentence_id': 's3',
        'offset_s': 1.5,
        'autoplay': true,
      });
      await settle();
      expect(player.opened, ['d1']);
      expect(player.current!.positionMs, 13500); // s3 starts at 12000
      expect(backend.playing, true);
    });

    test(
      'open without autoplay seeks but stays paused; same doc reuses',
      () async {
        await up();
        final c = player.current = await make('d1');
        api.send('command', {
          'id': 'o',
          'action': 'open',
          'doc_id': 'd1',
          'sentence_id': 's2',
          'offset_s': 0,
        });
        await settle();
        expect(player.opened, isEmpty);
        expect(c.positionMs, 5000);
        expect(backend.playing, false);
      },
    );

    test('one-player rule: starting here pauses a playing desktop', () async {
      await up();
      api.send('desktop_now_playing', {'doc_id': 'd1', 'playing': true});
      await settle();
      final c = player.current = await make('d1');
      await c.play();
      await settle();
      expect(api.posted, [
        {'action': 'pause'},
      ]);
    });

    test('no pause is sent when the desktop is not playing', () async {
      await up();
      api.send('desktop_now_playing', {'doc_id': 'd1', 'playing': false});
      await settle();
      final c = player.current = await make('d1');
      await c.play();
      await settle();
      expect(api.posted, isEmpty);
    });

    test(
      'transfer there: pauses here, opens on the desktop at the spot',
      () async {
        await up();
        final c = player.current = await make('d1');
        await c.seekTo(13000);
        await c.play();
        api.posted.clear();
        expect(await svc.transferToDesktop(), true);
        expect(backend.playing, false);
        expect(player.current, same(c)); // stays loaded
        expect(api.posted.single, {
          'action': 'open',
          'doc_id': 'd1',
          'sentence_id': 's3',
          'offset_s': 1.0,
          'autoplay': true,
        });
      },
    );

    test(
      'transfer there that cannot reach the desktop keeps playing',
      () async {
        await up();
        final c = player.current = await make('d1');
        await c.play();
        api.failPost = true;
        expect(await svc.transferToDesktop(), false);
        expect(backend.playing, true);
        expect(svc.message, 'Computer not connected');
      },
    );

    test('Play here: pauses the desktop, loads its spot, plays', () async {
      await up();
      api.send('desktop_now_playing', {
        'doc_id': 'd1',
        'playing': true,
        'sentence_id': 's2',
        'offset_s': 2.0,
        'position_ms': 99999,
      });
      await settle();
      api.posted.clear();
      expect(await svc.playHere(), true);
      expect(api.posted.first, {'action': 'pause'});
      expect(player.current!.positionMs, 7000);
      expect(backend.playing, true);
    });

    test('Play here falls back to position_ms for the same export', () async {
      await up();
      api.send('desktop_now_playing', {
        'doc_id': 'd1',
        'export_id': 'e1',
        'playing': false,
        'position_ms': 20000,
      });
      await settle();
      await svc.playHere();
      expect(player.current!.positionMs, 20000);
    });

    test('Play here without a reachable book fails quietly', () async {
      player = FakePlayer((_) async => throw StateError('x'));
      svc = ConnectService(
        api: () => api,
        isConnected: () => true,
        player: _NoDoc(),
      );
      addTearDown(svc.dispose);
      svc.start();
      await settle();
      api.send('desktop_now_playing', {'doc_id': 'zzz', 'playing': true});
      await settle();
      expect(await svc.playHere(), false);
      expect(svc.message, 'Could not open this book here');
    });

    test('commands to an unreachable desktop fail quietly', () async {
      online = false;
      expect(await svc.sendToDesktop({'action': 'play'}), false);
      expect(svc.message, 'Computer not connected');
    });
  });
}

class _NoDoc implements ConnectPlayer {
  @override
  PlayerController? get current => null;
  @override
  Future<PlayerController?> openDoc(String docId) async => null;
  @override
  Future<void> close() async {}
  @override
  Future<bool> resumeLast() async => false;
}
