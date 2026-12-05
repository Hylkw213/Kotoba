import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:kotoba_companion/player/player_entry.dart';

// Android's predictive back, sent the way the engine does it.
Future<void> _back(WidgetTester tester, String method, [double? progress]) {
  final args = progress == null
      ? null
      : <String, Object?>{
          'touchOffset': <double>[5.0, 300.0],
          'progress': progress,
          'swipeEdge': 0,
        };
  return tester.binding.defaultBinaryMessenger.handlePlatformMessage(
    'flutter/backgesture',
    const StandardMethodCodec().encodeMethodCall(MethodCall(method, args)),
    (_) {},
  );
}

Future<PageRoute<void>> _openPlayer(WidgetTester tester) async {
  final route = slideUpPlayerRoute(const Scaffold(body: Text('player')));
  await tester.pumpWidget(
    MaterialApp(
      home: Builder(
        builder: (context) => Scaffold(
          body: TextButton(
            onPressed: () => Navigator.of(context).push(route),
            child: const Text('open'),
          ),
        ),
      ),
    ),
  );
  await tester.tap(find.text('open'));
  await tester.pumpAndSettle();
  expect(find.text('player'), findsOneWidget);
  return route;
}

void main() {
  testWidgets('the back swipe plays the slide-down under the finger', (
    tester,
  ) async {
    final route = await _openPlayer(tester);
    await _back(tester, 'startBackGesture', 0.0);
    await _back(tester, 'updateBackGestureProgress', 0.4);
    await tester.pump();
    expect(route.animation!.value, closeTo(0.6, 0.001));
    expect(find.text('player'), findsOneWidget);

    await _back(tester, 'commitBackGesture');
    await tester.pumpAndSettle();
    expect(find.text('player'), findsNothing);
    expect(find.text('open'), findsOneWidget);
  });

  testWidgets('a cancelled back swipe slides the player back up', (
    tester,
  ) async {
    final route = await _openPlayer(tester);
    await _back(tester, 'startBackGesture', 0.0);
    await _back(tester, 'updateBackGestureProgress', 0.5);
    await tester.pump();
    expect(route.animation!.value, closeTo(0.5, 0.001));

    await _back(tester, 'cancelBackGesture');
    await tester.pumpAndSettle();
    expect(route.animation!.value, 1.0);
    expect(find.text('player'), findsOneWidget);
  });
}
