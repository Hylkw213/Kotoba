// What keeps the phone awake: with the screen off a playing book may not ask
// for its place many times a second, nor a paused one for its audio.
import 'dart:typed_data';

import 'package:flutter/services.dart';
import 'package:flutter/widgets.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:just_audio/just_audio.dart';
import 'package:kotoba_companion/player/audio_backend.dart';
import 'package:kotoba_companion/player/player_controller.dart';
import 'package:kotoba_companion/player/player_store.dart';
import 'package:kotoba_companion/player/stream_backend.dart';
import 'package:kotoba_companion/player/when_changed.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'phone_voice_test.dart' show Prepared;
import 'player_test.dart' show download, timeline;
import 'support/fake_player.dart';

/// Plays by the test's clock.
class _Player extends FakeAudioPlayer {
  _Player(this.now) : super((_) => 3600);
  final DateTime Function() now;
  DateTime? _since;
  Duration _from = Duration.zero;

  @override
  Duration get position =>
      _from + (_since == null ? Duration.zero : now().difference(_since!));

  @override
  Future<void> play() {
    _since ??= now();
    return super.play();
  }

  @override
  Future<void> pause() {
    _from = position;
    _since = null;
    return super.pause();
  }

  @override
  Future<void> seek(Duration? p, {int? index}) {
    _from = p ?? Duration.zero;
    if (_since != null) _since = now();
    return super.seek(p, index: index);
  }

  @override
  Future<Duration?> setFilePath(
    String filePath, {
    Duration? initialPosition,
    bool preload = true,
    dynamic tag,
  }) async {
    await setAudioSources([AudioSource.uri(Uri.file(filePath))]);
    return const Duration(seconds: 30);
  }
}

class _Counting extends Prepared {
  _Counting(super.ready);
  int asked = 0;
  @override
  Future<Uint8List?> chunkAudio(String id) {
    asked++;
    return super.chunkAudio(id);
  }
}

void main() {
  setUp(() {
    // No audio session here; unanswered, its channel would hang these tests.
    TestWidgetsFlutterBinding.ensureInitialized();
    TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
        .setMockMethodCallHandler(
          const MethodChannel('com.ryanheise.audio_session'),
          (_) async => null,
        );
  });

  Future<(PlayerController, _Player)> open(WidgetTester t) async {
    SharedPreferences.setMockInitialValues({});
    final p = _Player(t.binding.clock.now);
    final c = PlayerController(
      download: download,
      backend: JustAudioBackend(player: p),
      store: PlayerStore(await SharedPreferences.getInstance()),
      timeline: timeline,
      now: t.binding.clock.now,
    );
    await c.init();
    await t.pump();
    return (c, p);
  }

  Future<void> run(WidgetTester t, int seconds) async {
    for (var i = 0; i < seconds * 20; i++) {
      await t.pump(const Duration(milliseconds: 50));
    }
  }

  testWidgets('off screen the place comes once a second', (t) async {
    final (c, _) = await open(t);
    await c.play();
    await t.pump();
    var told = 0;
    c.addListener(() => told++);
    await run(t, 5);
    expect(told, inInclusiveRange(20, 27));

    told = 0;
    c.onScreen = false;
    await run(t, 5);
    expect(told, inInclusiveRange(4, 6));

    told = 0;
    c.onScreen = true;
    await run(t, 5);
    expect(told, inInclusiveRange(20, 28));
    await t.runAsync(c.close);
  });

  testWidgets('off screen a pause, a skip and the media session still go by '
      'the exact place', (t) async {
    final (c, _) = await open(t);
    await c.play();
    await t.pump();
    c.onScreen = false;
    await t.pump(const Duration(seconds: 2));
    await t.pump(const Duration(milliseconds: 700));
    expect(c.positionMs, lessThan(2100));
    expect(c.positionNowMs, 2700);
    await c.forward();
    expect(c.positionMs, 2700 + 15000);
    await t.pump(const Duration(milliseconds: 800));
    await c.pause();
    await t.pump();
    expect(c.playing, isFalse);
    expect(c.positionMs, 2700 + 15000 + 800);
    await t.runAsync(c.close);
  });

  testWidgets('off screen the sleep timer still stops at the chapter\'s end', (
    t,
  ) async {
    final (c, p) = await open(t);
    await c.seekTo(10000);
    await c.play();
    c.setSleepEndOfChapter(); // at 20 s
    c.onScreen = false;
    await run(t, 9);
    expect(c.playing, isTrue);
    await run(t, 2);
    expect(c.playing, isFalse);
    expect(p.position.inMilliseconds, inInclusiveRange(19400, 20050));
    await t.runAsync(c.close);
  });

  testWidgets('a paused book asks less and less for a part that is not made '
      'yet; Play asks at once', (t) async {
    final source = _Counting({0})..online = true;
    final b = JustAudioStreamBackend(
      source: source,
      docId: 'd1',
      player: _Player(t.binding.clock.now),
    );
    await b.load('');
    await b.seek(Duration.zero);
    await run(t, 60);
    final before = source.asked;
    await run(t, 120);
    expect(source.asked - before, lessThanOrEqualTo(5)); // was 24
    final paused = source.asked;
    await b.play();
    await t.pump(const Duration(milliseconds: 10));
    expect(source.asked, greaterThan(paused));
    await t.runAsync(b.dispose);
    await t.pump(const Duration(seconds: 31));
  });

  testWidgets('WhenChanged only builds when what it shows changed', (t) async {
    final place = ValueNotifier(0);
    addTearDown(place.dispose);
    var built = 0;
    await t.pumpWidget(
      WhenChanged(
        listenable: place,
        keyOf: () => place.value ~/ 1000,
        builder: (_) {
          built++;
          return Text(
            '${place.value ~/ 1000}',
            textDirection: TextDirection.ltr,
          );
        },
      ),
    );
    for (var ms = 100; ms <= 2000; ms += 100) {
      place.value = ms;
      await t.pump();
    }
    expect(built, 3);
    expect(find.text('2'), findsOneWidget);
  });
}
