import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:kotoba_companion/app.dart';
import 'package:kotoba_companion/protocol/models.dart';
import 'package:kotoba_companion/state/app_state.dart';
import 'package:kotoba_companion/widgets/error_state.dart';
import 'package:kotoba_companion/widgets/skeleton.dart';

import 'history_test.dart' show doc;
import 'widget_test.dart' show makeDeps, FakeApi;

void main() {
  group('Skeleton', () {
    testWidgets('animates by default', (t) async {
      await t.pumpWidget(
        const MaterialApp(home: Skeleton(width: 40, height: 40)),
      );
      expect(t.hasRunningAnimations, isTrue);
    });

    testWidgets('is static when animations are disabled', (t) async {
      await t.pumpWidget(
        const MediaQuery(
          data: MediaQueryData(disableAnimations: true),
          child: MaterialApp(home: Skeleton(width: 40, height: 40)),
        ),
      );
      expect(t.hasRunningAnimations, isFalse);
    });

    testWidgets('cover is 2:3', (t) async {
      await t.pumpWidget(
        const MaterialApp(home: Center(child: SkeletonCover(width: 80))),
      );
      expect(t.getSize(find.byType(Skeleton)), const Size(80, 120));
      await t.pumpWidget(const SizedBox());
    });
  });

  group('ErrorState', () {
    testWidgets('shows text and Try again calls back', (t) async {
      var n = 0;
      await t.pumpWidget(
        MaterialApp(
          home: Scaffold(
            body: ErrorState(
              title: 'Nope',
              message: 'Because',
              onRetry: () => n++,
            ),
          ),
        ),
      );
      expect(find.text('Nope'), findsOneWidget);
      expect(find.text('Because'), findsOneWidget);
      await t.tap(find.text('Try again'));
      expect(n, 1);
    });
  });

  group('library screen', () {
    testWidgets('skeleton while loading, ErrorState on failure, then retry', (
      t,
    ) async {
      t.view.physicalSize = const Size(1080, 2400);
      t.view.devicePixelRatio = 2.8125;
      addTearDown(t.view.reset);
      final deps = await makeDeps(ConnStatus.connected);
      final api = _SlowApi();
      deps.app.api = api;
      await t.pumpWidget(KotobaApp(deps: deps));
      await t.tap(
        find.descendant(
          of: find.byType(NavigationBar),
          matching: find.text('Library'),
        ),
      );
      await t.pump();
      expect(find.byType(SkeletonCover), findsWidgets);
      api.fail();
      await t.pump();
      await t.pump();
      expect(find.byKey(const Key('library-error')), findsOneWidget);
      expect(find.byType(SkeletonCover), findsNothing);
      api.ok = true;
      await t.tap(find.text('Try again'));
      await t.pumpAndSettle();
      expect(find.byKey(const Key('library-error')), findsNothing);
      expect(find.text('Moby'), findsOneWidget);
    });
  });
}

class _SlowApi extends FakeApi {
  final _gate = Completer<void>();
  bool ok = false;
  void fail() => _gate.complete();
  @override
  Future<List<DocSummary>> listDocs() async {
    if (!ok) {
      await _gate.future;
      throw ApiException(500, 'boom');
    }
    return [doc('m', title: 'Moby')];
  }
}
