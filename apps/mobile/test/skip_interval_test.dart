import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:kotoba_companion/player/skip_icon.dart';
import 'package:kotoba_companion/screens/listening_settings_screen.dart';
import 'package:kotoba_companion/state/app_state.dart';
import 'package:kotoba_companion/storage/stores.dart';
import 'package:kotoba_companion/ui/ui.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'player_test.dart' show FakeBackend, makeController, openScreen;

class _App extends AppState {
  _App(SharedPreferences p)
    : super(
        desktopStore: DesktopStore(p),
        credentialStore: MemoryCredentialStore(),
      );
  bool online = true;
  @override
  bool get isConnected => online;
}

void main() {
  group('SkipIcon', () {
    Future<void> pump(WidgetTester t, int s, bool fwd) => t.pumpWidget(
      MaterialApp(
        home: IconTheme(
          data: const IconThemeData(size: 32),
          child: SkipIcon(seconds: s, forward: fwd),
        ),
      ),
    );

    testWidgets('10 and 30 use the Material icons', (t) async {
      await pump(t, 10, false);
      expect(find.byIcon(Icons.replay_10_rounded), findsOneWidget);
      await pump(t, 30, true);
      expect(find.byIcon(Icons.forward_30_rounded), findsOneWidget);
    });

    testWidgets('every interval shows its number on both sides', (t) async {
      for (final fwd in [false, true]) {
        for (final sec in [10, 15, 30, 45, 60]) {
          await pump(t, sec, fwd);
          if (sec == 10 || sec == 30) {
            final icon = fwd
                ? (sec == 10
                      ? Icons.forward_10_rounded
                      : Icons.forward_30_rounded)
                : (sec == 10
                      ? Icons.replay_10_rounded
                      : Icons.replay_30_rounded);
            expect(find.byIcon(icon), findsOneWidget, reason: '$sec $fwd');
          } else {
            // Circular arrow (mirrored for forward) with the number inside.
            expect(find.text('$sec'), findsOneWidget, reason: '$sec $fwd');
            expect(find.byIcon(Icons.replay_rounded), findsOneWidget);
            expect(find.byIcon(Icons.forward_rounded), findsNothing);
            final flip = t.widget<Transform>(
              find.byKey(Key(fwd ? 'skip-icon-forward' : 'skip-icon-back')),
            );
            final m = flip.transform.storage;
            expect(m[0], fwd ? -1.0 : 1.0, reason: 'x scale for $sec $fwd');
            // The number sits at the icon's centre and is not mirrored.
            final box = t.getCenter(find.byIcon(Icons.replay_rounded));
            final num = t.getCenter(find.text('$sec'));
            expect((num.dx - box.dx).abs(), lessThan(1));
          }
        }
      }
    });
  });

  group('player buttons', () {
    testWidgets('default to 15 back / 30 forward and follow live changes', (
      t,
    ) async {
      var back = 15;
      var fwd = 30;
      final b = FakeBackend();
      b.duration = const Duration(minutes: 5);
      final c = await makeController(
        b,
        skipBackSeconds: () => back,
        skipForwardSeconds: () => fwd,
      );
      await openScreen(t, c);
      expect(find.byTooltip('Back 15 seconds'), findsOneWidget);
      expect(find.byTooltip('Forward 30 seconds'), findsOneWidget);
      await t.tap(find.byKey(const Key('skip-fwd')));
      await t.pump();
      expect(b.position, const Duration(seconds: 30));
      await t.tap(find.byKey(const Key('skip-back')));
      await t.pump();
      expect(b.position, const Duration(seconds: 15));
      // The setting changes (e.g. from the desktop): the next skip uses it,
      // which is also what the notification / lock screen call (`rewind()`).
      back = 60;
      fwd = 10;
      await c.forward();
      expect(b.position, const Duration(seconds: 25));
      await c.rewind();
      expect(b.position, Duration.zero);
    });

    test('controller defaults without providers', () async {
      final c = await makeController(FakeBackend());
      expect(c.skipBack, const Duration(seconds: 15));
      expect(c.skipForward, const Duration(seconds: 30));
    });
  });

  group('DesktopStore', () {
    test('caches the intervals with defaults 15 / 30', () async {
      SharedPreferences.setMockInitialValues({});
      final s = DesktopStore(await SharedPreferences.getInstance());
      expect((s.skipBackS, s.skipForwardS), (15, 30));
      await s.saveSkipBackS(45);
      await s.saveSkipForwardS(10);
      expect((s.skipBackS, s.skipForwardS), (45, 10));
    });
  });

  group('SkipIntervalTile', () {
    Future<_App> pump(
      WidgetTester t, {
      bool online = true,
      Map<String, Object> prefs = const {},
      bool forward = false,
      List<int>? saved,
    }) async {
      SharedPreferences.setMockInitialValues(prefs);
      final app = _App(await SharedPreferences.getInstance())..online = online;
      await t.pumpWidget(
        MaterialApp(
          home: Scaffold(
            body: SkipIntervalTile(
              app: app,
              forward: forward,
              save: (v) async => saved?.add(v),
            ),
          ),
        ),
      );
      return app;
    }

    testWidgets('shows the cached value offline, changeable', (t) async {
      final saved = <int>[];
      await pump(t, online: false, prefs: {'skip_back_s': 45}, saved: saved);
      final d = t.widget<ChoiceTile<int>>(
        find.byKey(const Key('skip-back-pick')),
      );
      expect(d.value, 45);
      await t.tap(find.byKey(const Key('skip-back-pick')));
      await t.pumpAndSettle();
      await t.tap(find.text('10 seconds').last);
      await t.pumpAndSettle();
      expect(saved, [10]);
    });

    testWidgets('writes a pick when connected', (t) async {
      final saved = <int>[];
      await pump(t, forward: true, saved: saved);
      final d = t.widget<ChoiceTile<int>>(
        find.byKey(const Key('skip-forward-pick')),
      );
      expect(d.value, 30);
      await t.tap(find.byKey(const Key('skip-forward-pick')));
      await t.pumpAndSettle();
      await t.tap(find.text('60 seconds').last);
      await t.pumpAndSettle();
      expect(saved, [60]);
    });
  });
}
