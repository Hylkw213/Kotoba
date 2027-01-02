import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:kotoba_companion/player/logic/shake_detector.dart';
import 'package:kotoba_companion/player/player_controller.dart';
import 'package:kotoba_companion/player/player_store.dart';
import 'package:kotoba_companion/screens/listening_settings_screen.dart';
import 'package:kotoba_companion/state/app_state.dart';
import 'package:kotoba_companion/storage/stores.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'player_test.dart' show FakeBackend, download, timeline;

const _still = AccelSample(0.1, -0.1, 9.8);
const _jolt = AccelSample(35, 1, 2);

class _App extends AppState {
  _App(SharedPreferences p)
    : super(
        desktopStore: DesktopStore(p),
        credentialStore: MemoryCredentialStore(),
      );
}

void main() {
  late DateTime clock;
  late bool enabled;
  late StreamController<AccelSample> accel;
  late FakeBackend b;
  late PlayerController c;

  Future<void> make() async {
    SharedPreferences.setMockInitialValues({});
    clock = DateTime(2026, 1, 1, 22);
    enabled = true;
    accel = StreamController<AccelSample>.broadcast();
    b = FakeBackend();
    c = PlayerController(
      download: download,
      backend: b,
      store: PlayerStore(await SharedPreferences.getInstance()),
      timeline: timeline,
      now: () => clock,
      shakeToExtendEnabled: () => enabled,
      accelerometer: () => accel.stream,
    );
    addTearDown(c.close);
    await c.init();
  }

  /// One shake: two jolts 200 ms apart (a still sample between).
  Future<void> shake(WidgetTester t) async {
    accel.add(_jolt);
    await t.pump(const Duration(milliseconds: 100));
    clock = clock.add(const Duration(milliseconds: 100));
    accel.add(_still);
    await t.pump(const Duration(milliseconds: 100));
    clock = clock.add(const Duration(milliseconds: 100));
    accel.add(_jolt);
    await t.pump();
  }

  testWidgets('accelerometer is only listened to in the last two minutes of '
      'a timer', (t) async {
    await make();
    expect(accel.hasListener, isFalse);
    c.setSleepAfter(const Duration(minutes: 15));
    expect(accel.hasListener, isFalse);
    clock = clock.add(const Duration(minutes: 12, seconds: 59));
    await t.pump(const Duration(milliseconds: 300));
    expect(accel.hasListener, isFalse);
    clock = clock.add(const Duration(seconds: 1));
    await t.pump(const Duration(milliseconds: 300));
    expect(accel.hasListener, isTrue);
    await shake(t); // the full time again: nothing to listen for
    expect(c.shakeExtensions, 1);
    expect(accel.hasListener, isFalse);
    clock = clock.add(const Duration(minutes: 14));
    await t.pump(const Duration(milliseconds: 300));
    expect(accel.hasListener, isTrue);
    c.cancelSleep();
    expect(accel.hasListener, isFalse);
  });

  testWidgets('end of chapter: not listened to while paused', (t) async {
    await make();
    await c.play();
    c.setSleepEndOfChapter(); // 10 s left
    await t.pump(const Duration(milliseconds: 300));
    expect(accel.hasListener, isTrue);
    await c.pause();
    await t.pump(const Duration(milliseconds: 300));
    expect(accel.hasListener, isFalse);
    c.cancelSleep();
  });

  testWidgets('setting off: no listening; turning it on starts it', (t) async {
    await make();
    enabled = false;
    c.setSleepAfter(const Duration(minutes: 1));
    expect(accel.hasListener, isFalse);
    enabled = true;
    await t.pump(const Duration(milliseconds: 300));
    expect(accel.hasListener, isTrue);
    c.cancelSleep();
  });

  testWidgets('a shake resets a fading duration timer and undoes the fade', (
    t,
  ) async {
    await make();
    c.setSleepAfter(const Duration(minutes: 15));
    clock = clock.add(const Duration(minutes: 14, seconds: 55)); // 5 s left
    await t.pump(const Duration(milliseconds: 300));
    expect(b.volume, lessThan(0.6));
    await shake(t);
    expect(c.shakeExtensions, 1);
    expect(b.volume, 1.0);
    expect(c.sleep.endsAt, clock.add(const Duration(minutes: 15)));
    expect(c.sleepRemaining!.inMinutes, 15);
    c.cancelSleep();
  });

  testWidgets('one swing (consecutive jolt samples) does not extend', (
    t,
  ) async {
    await make();
    c.setSleepAfter(const Duration(minutes: 1));
    for (var i = 0; i < 3; i++) {
      accel.add(_jolt);
      await t.pump(const Duration(milliseconds: 10));
      clock = clock.add(const Duration(milliseconds: 10));
    }
    expect(c.shakeExtensions, 0);
    c.cancelSleep();
  });

  testWidgets('end of chapter: a shake moves to the end of the next chapter', (
    t,
  ) async {
    await make();
    await c.play();
    await t.pump();
    c.setSleepEndOfChapter(); // chapter 1 ends at 10 s
    expect(c.sleep.chapterEndMs, 10000);
    await shake(t);
    expect(c.sleep.chapterEndMs, 20000);
    expect(c.shakeExtensions, 1);
    c.cancelSleep();
    await c.pause();
  });

  testWidgets(
    'end of chapter: going to a later chapter takes the timer along',
    (t) async {
      await make();
      await c.play();
      c.setSleepEndOfChapter();
      await c.nextChapter();
      await t.pump(const Duration(milliseconds: 300));
      expect(c.playing, isTrue);
      expect(c.sleep.chapterEndMs, 20000);
      // Within the chapter it stays.
      await c.seekTo(15000);
      expect(c.sleep.chapterEndMs, 20000);
      c.cancelSleep();
      await c.pause();
    },
  );

  testWidgets('a shake with no timer does nothing', (t) async {
    await make();
    c.extendSleepByShake();
    expect(c.shakeExtensions, 0);
  });

  group('ShakeToExtendTile', () {
    testWidgets('defaults off, toggles and persists locally', (t) async {
      SharedPreferences.setMockInitialValues({});
      final app = _App(await SharedPreferences.getInstance());
      await t.pumpWidget(
        MaterialApp(
          home: Scaffold(body: ShakeToExtendTile(app: app)),
        ),
      );
      SwitchListTile tile() =>
          t.widget(find.byKey(const Key('shake-to-extend')));
      expect(tile().value, isFalse);
      await t.tap(find.byKey(const Key('shake-to-extend')));
      await t.pump();
      expect(app.shakeToExtend, isTrue);
      expect(tile().value, isTrue);
    });
  });
}
