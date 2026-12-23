import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:kotoba_companion/ui/ui.dart';

Widget _host(Widget Function(BuildContext) child) => MaterialApp(
  home: Scaffold(body: Builder(builder: child)),
);

void main() {
  testWidgets('showConfirmDialog: the action answers true, Cancel false', (
    tester,
  ) async {
    bool? answer;
    await tester.pumpWidget(
      _host(
        (context) => TextButton(
          onPressed: () async => answer = await showConfirmDialog(
            context,
            title: 'Delete it?',
            message: 'Gone for good.',
            confirmLabel: 'Delete',
            confirmKey: const Key('go'),
            destructive: true,
          ),
          child: const Text('open'),
        ),
      ),
    );
    await tester.tap(find.text('open'));
    await tester.pumpAndSettle();
    expect(find.text('Delete it?'), findsOneWidget);
    expect(find.text('Gone for good.'), findsOneWidget);
    await tester.tap(find.byKey(const Key('go')));
    await tester.pumpAndSettle();
    expect(answer, isTrue);

    await tester.tap(find.text('open'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Cancel'));
    await tester.pumpAndSettle();
    expect(answer, isFalse);
  });

  testWidgets('showTextInputDialog returns the trimmed text', (tester) async {
    String? name;
    await tester.pumpWidget(
      _host(
        (context) => TextButton(
          onPressed: () async => name = await showTextInputDialog(
            context,
            title: 'Rename',
            label: 'Name',
            confirmLabel: 'Rename',
            initial: 'Old',
            fieldKey: const Key('field'),
          ),
          child: const Text('open'),
        ),
      ),
    );
    await tester.tap(find.text('open'));
    await tester.pumpAndSettle();
    await tester.enterText(find.byKey(const Key('field')), '  New  ');
    await tester.pump();
    await tester.tap(find.widgetWithText(FilledButton, 'Rename'));
    await tester.pumpAndSettle();
    expect(name, 'New');
  });

  testWidgets('showSheet opens its content; showMessage shows a message', (
    tester,
  ) async {
    await tester.pumpWidget(
      _host(
        (context) => Column(
          children: [
            TextButton(
              onPressed: () => showSheet<void>(
                context,
                maxHeightFactor: 0.5,
                builder: (_) => const Text('in the sheet'),
              ),
              child: const Text('sheet'),
            ),
            TextButton(
              onPressed: () => showMessage(
                context,
                'Saved',
                actionLabel: 'Undo',
                onAction: () {},
              ),
              child: const Text('message'),
            ),
          ],
        ),
      ),
    );
    await tester.tap(find.text('message'));
    await tester.pump();
    expect(find.text('Saved'), findsOneWidget);
    expect(find.text('Undo'), findsOneWidget);
    await tester.tap(find.text('sheet'));
    await tester.pumpAndSettle();
    expect(find.text('in the sheet'), findsOneWidget);
  });

  testWidgets('PlayButton: play, pause, and a spinner while busy', (
    tester,
  ) async {
    Future<void> show(bool playing, {bool busy = false}) => tester.pumpWidget(
      _host((_) => PlayButton(playing: playing, busy: busy, onPressed: () {})),
    );
    await show(false);
    expect(find.byIcon(Icons.play_arrow_rounded), findsOneWidget);
    expect(find.byTooltip('Play'), findsOneWidget);
    await show(true);
    expect(find.byIcon(Icons.pause_rounded), findsOneWidget);
    await show(true, busy: true);
    expect(find.byType(CircularProgressIndicator), findsOneWidget);
  });

  testWidgets('NoticeBanner shows its message and runs its action', (
    tester,
  ) async {
    var tapped = false;
    await tester.pumpWidget(
      _host(
        (_) => NoticeBanner(
          message: 'Offline',
          icon: Icons.cloud_off_rounded,
          isError: true,
          actionLabel: 'Retry',
          onAction: () => tapped = true,
        ),
      ),
    );
    expect(find.text('Offline'), findsOneWidget);
    await tester.tap(find.byKey(const Key('banner-action')));
    expect(tapped, isTrue);
  });

  testWidgets('buttons: touch size, option and danger buttons', (tester) async {
    await tester.pumpWidget(
      _host(
        (_) => Column(
          children: [
            TouchIconButton(
              key: const Key('t'),
              tooltip: 'Next',
              size: 44,
              icon: const Icon(Icons.skip_next_rounded),
              onPressed: () {},
            ),
            OptionButton(
              selected: true,
              onPressed: () {},
              child: const Text('Here'),
            ),
            OptionButton(
              selected: false,
              onPressed: () {},
              child: const Text('There'),
            ),
            DangerTextButton(onPressed: () {}, child: const Text('Delete')),
            IconLabelButton(
              icon: const Icon(Icons.speed_rounded),
              label: '1.0×',
              onPressed: () {},
            ),
          ],
        ),
      ),
    );
    expect(
      tester.getSize(find.byKey(const Key('t'))).height,
      greaterThanOrEqualTo(44),
    );
    expect(find.widgetWithText(FilledButton, 'Here'), findsOneWidget);
    expect(find.widgetWithText(OutlinedButton, 'There'), findsOneWidget);
    expect(find.text('Delete'), findsOneWidget);
    expect(find.text('1.0×'), findsOneWidget);
  });
}
