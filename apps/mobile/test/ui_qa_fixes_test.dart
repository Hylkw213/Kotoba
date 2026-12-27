import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:kotoba_companion/protocol/pair_uri.dart';
import 'package:kotoba_companion/screens/pair_screen.dart';
import 'package:kotoba_companion/theme/kotoba_theme.dart';
import 'package:mobile_scanner/mobile_scanner.dart';

void main() {
  for (final b in Brightness.values) {
    testWidgets('large app bar title is headline-sized ($b)', (t) async {
      await t.pumpWidget(
        MaterialApp(
          theme: kotobaTheme(b),
          home: Scaffold(
            body: CustomScrollView(
              slivers: [
                SliverAppBar.large(pinned: true, title: const Text('Library')),
                const SliverToBoxAdapter(child: SizedBox(height: 2000)),
              ],
            ),
          ),
        ),
      );
      await t.pump();
      final sizes = find
          .text('Library')
          .evaluate()
          .map((e) => DefaultTextStyle.of(e).style)
          .toList();
      const headline = 28.0; // M3 headlineMedium
      expect(sizes.any((s) => s.fontSize == headline), isTrue);
    });
  }

  testWidgets('camera permission denied copy', (t) async {
    await t.pumpWidget(
      MaterialApp(
        home: Scaffold(
          body: cameraErrorState(
            MobileScannerErrorCode.permissionDenied,
            () {},
          ),
        ),
      ),
    );
    expect(find.text('Camera access is off'), findsOneWidget);
    expect(find.textContaining('Allow camera access'), findsOneWidget);
    expect(find.text('Paste link instead'), findsOneWidget);
    expect(find.textContaining('permissionDenied'), findsNothing);
  });

  testWidgets('camera unavailable copy', (t) async {
    await t.pumpWidget(
      MaterialApp(
        home: Scaffold(
          body: cameraErrorState(MobileScannerErrorCode.genericError, () {}),
        ),
      ),
    );
    expect(find.text('Camera unavailable'), findsOneWidget);
    expect(find.textContaining("Phone panel"), findsOneWidget);
  });

  testWidgets('camera denied offers Open settings', (t) async {
    var opened = 0;
    await t.pumpWidget(
      MaterialApp(
        home: Scaffold(
          body: cameraErrorState(
            MobileScannerErrorCode.permissionDenied,
            () {},
            onOpenSettings: () => opened++,
          ),
        ),
      ),
    );
    await t.tap(find.text('Open settings'));
    expect(opened, 1);
  });

  testWidgets('pair screen waits for Scan code before the camera', (t) async {
    // PairScreen needs Deps only once pairing; the idle view does not.
    await t.pumpWidget(const MaterialApp(home: PairScreen()));
    expect(find.text('Pair with Kotoba on your computer'), findsOneWidget);
    expect(find.text('Pair with Kotoba'), findsNothing);
    expect(find.byKey(const Key('scan-code')), findsOneWidget);
    expect(find.byType(MobileScanner), findsNothing);
    expect(find.text('Paste link instead'), findsOneWidget);
  });

  testWidgets('a damaged pasted link gets a plain message (#273)', (t) async {
    await t.pumpWidget(const MaterialApp(home: PairScreen()));
    await t.ensureVisible(find.byKey(const Key('toggle-paste')));
    await t.tap(find.byKey(const Key('toggle-paste')));
    await t.pump();
    await t.enterText(find.byType(TextField), 'kotoba-pair:?v=2&name=%E0%A4');
    await t.ensureVisible(find.text('Pair'));
    await t.tap(find.text('Pair'));
    await t.pump();
    final error = t.widget<Text>(find.byKey(const Key('pair-error')));
    expect(error.data, PairUri.damaged);
    expect(find.textContaining('UTF-8'), findsNothing);
  });
}
