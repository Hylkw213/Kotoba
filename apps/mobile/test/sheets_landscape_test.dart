// The sheets with the phone on its side: less high than what is in them, so
// they scroll.
import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:kotoba_companion/app.dart';
import 'package:kotoba_companion/player/book_actions.dart';
import 'package:kotoba_companion/player/player_screen.dart';
import 'package:kotoba_companion/screens/book_menu.dart';
import 'package:kotoba_companion/state/app_state.dart';

import 'player_test.dart' show FakeBackend, makeController;
import 'widget_test.dart' show makeDeps;

void main() {
  void onItsSide(WidgetTester t) {
    t.view.physicalSize = const Size(780, 360);
    t.view.devicePixelRatio = 1;
    addTearDown(t.view.reset);
  }

  /// The page a sheet is opened from.
  Future<BuildContext> page(WidgetTester t) async {
    onItsSide(t);
    final d = await makeDeps(ConnStatus.searching);
    await t.pumpWidget(
      Deps(
        app: d.app,
        downloads: d.downloads,
        uploads: d.uploads,
        tracker: d.tracker,
        child: const MaterialApp(home: Scaffold(body: Text('page'))),
      ),
    );
    return t.element(find.text('page'));
  }

  Future<void> reach(WidgetTester t, String key) async {
    final f = find.byKey(Key(key));
    await t.ensureVisible(f);
    await t.pumpAndSettle();
    expect(f.hitTestable(), findsOneWidget);
  }

  testWidgets('speed', (t) async {
    onItsSide(t);
    final c = await makeController(FakeBackend());
    await t.pumpWidget(MaterialApp(home: PlayerScreen(controller: c)));
    await t.pump();
    await t.tap(find.byKey(const Key('speed')));
    await t.pumpAndSettle();
    await reach(t, 'speed-2.0');
  });

  testWidgets('Save as audio file', (t) async {
    final c = await makeController(FakeBackend());
    final context = await page(t);
    unawaited(
      showSaveSheet(context, c, [
        BookAction.saveM4b,
        BookAction.saveMp3,
        BookAction.saveChapters,
      ], show: (_, _) async {}),
    );
    await t.pumpAndSettle();
    await reach(t, 'save-saveChapters');
  });

  testWidgets('More, for the selected books', (t) async {
    final context = await page(t);
    unawaited(showSelectionMore(context, count: 2, anyQueued: true));
    await t.pumpAndSettle();
    await reach(t, 'selection-more-delete');
  });
}
