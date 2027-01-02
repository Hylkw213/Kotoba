import 'package:flutter/material.dart';
import 'package:flutter/rendering.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:kotoba_companion/ui/ui.dart';

Widget _host(Widget Function(BuildContext) child) => MaterialApp(
  home: Scaffold(body: Builder(builder: child)),
);

void main() {
  testWidgets('TaskProgress says how far it is, when that is known', (
    tester,
  ) async {
    await tester.pumpWidget(
      _host((_) => const TaskProgress(label: 'Matching', fraction: 0.426)),
    );
    expect(find.text('Matching 42%'), findsOneWidget);
    await tester.pumpWidget(
      _host((_) => const TaskProgress(label: 'Starting…')),
    );
    expect(find.text('Starting…'), findsOneWidget);
    expect(
      tester
          .widget<LinearProgressIndicator>(find.byType(LinearProgressIndicator))
          .value,
      isNull,
    );
  });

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

  testWidgets('a Hebrew title keeps its "!" at its end, on the left', (
    tester,
  ) async {
    expect(ownDirection('The Mill (part 1)!'), 'The Mill (part 1)!');
    await tester.pumpWidget(
      _host(
        (context) => const ItemRow(cover: SizedBox(), title: 'שלום!', meta: ''),
      ),
    );
    final title = tester.renderObject<RenderParagraph>(
      find.textContaining('שלום', findRichText: true),
    );
    final text = title.text.toPlainText();
    double left(String s) => title
        .getBoxesForSelection(
          TextSelection(
            baseOffset: text.indexOf(s),
            extentOffset: text.indexOf(s) + 1,
          ),
        )
        .single
        .left;
    expect(left('!'), lessThan(left('ם')));
    expect(left('ם'), lessThan(left('ש')));
    // It still starts at the side where the others do.
    expect(title.textDirection, TextDirection.ltr);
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

  testWidgets('showFormSheet: above the keyboard, and what does not fit '
      'scrolls', (tester) async {
    tester.view.physicalSize = const Size(780, 360);
    tester.view.devicePixelRatio = 1;
    tester.view.viewInsets = const FakeViewPadding(bottom: 200);
    addTearDown(tester.view.reset);
    await tester.pumpWidget(
      _host(
        (context) => TextButton(
          onPressed: () => showFormSheet<void>(
            context,
            const Column(children: [SizedBox(height: 200), Text('the end')]),
          ),
          child: const Text('open'),
        ),
      ),
    );
    await tester.tap(find.text('open'));
    await tester.pumpAndSettle();
    await tester.ensureVisible(find.text('the end'));
    await tester.pumpAndSettle();
    expect(tester.getRect(find.text('the end')).bottom, lessThan(161));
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
            const TurtleIcon(active: true),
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
    expect(tester.getSize(find.byType(TurtleIcon)), const Size(24, 24));
  });

  testWidgets('showTopSheet: slides a page in from the top, back closes it', (
    tester,
  ) async {
    await tester.pumpWidget(
      _host(
        (context) => TextButton(
          onPressed: () => showTopSheet<void>(
            context,
            builder: (_) => const Scaffold(body: Text('From above')),
          ),
          child: const Text('open'),
        ),
      ),
    );
    await tester.tap(find.text('open'));
    await tester.pump();
    await tester.pump(const Duration(milliseconds: 100));
    // On its way down: above where it ends.
    expect(tester.getTopLeft(find.text('From above')).dy, lessThan(0));
    await tester.pumpAndSettle();
    expect(tester.getTopLeft(find.text('From above')).dy, 0);
    final nav = tester.state<NavigatorState>(find.byType(Navigator));
    nav.pop();
    await tester.pumpAndSettle();
    expect(find.text('From above'), findsNothing);
  });

  testWidgets('DropdownChip: shows the choice, the menu changes it', (
    tester,
  ) async {
    var value = 'a';
    await tester.pumpWidget(
      MaterialApp(
        home: Scaffold(
          body: StatefulBuilder(
            builder: (context, setState) => DropdownChip<String>(
              options: const [
                DropdownChipOption(
                  'a',
                  'Full',
                  description: 'All of it',
                  count: 2,
                ),
                DropdownChipOption('b', 'Some', count: 3),
              ],
              value: value,
              onChanged: (v) => setState(() => value = v),
            ),
          ),
        ),
      ),
    );
    expect(find.text('Full  2'), findsOneWidget);
    expect(find.text('Some  3'), findsNothing);
    await tester.tap(find.text('Full  2'));
    await tester.pumpAndSettle();
    expect(find.text('All of it'), findsOneWidget);
    // Back closes the menu only.
    await tester.binding.handlePopRoute();
    await tester.pumpAndSettle();
    expect(find.text('All of it'), findsNothing);
    expect(find.text('Full  2'), findsOneWidget);
    await tester.tap(find.text('Full  2'));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('dropdown-chip-b')));
    await tester.pumpAndSettle();
    expect(value, 'b');
    expect(find.text('Some  3'), findsOneWidget);
    expect(find.text('All of it'), findsNothing);
  });

  testWidgets('ProgressLine: its thickness, its label with the percentage', (
    tester,
  ) async {
    await tester.pumpWidget(
      _host(
        (_) => const ProgressLine(
          value: 1.4,
          size: ProgressSize.edge,
          label: 'Playing',
        ),
      ),
    );
    final bar = tester.widget<LinearProgressIndicator>(
      find.byType(LinearProgressIndicator),
    );
    expect((bar.value, bar.minHeight, bar.semanticsValue), (1.0, 2.0, '100%'));
    await tester.pumpWidget(_host((_) => const ProgressLine(value: null)));
    expect(
      tester
          .widget<LinearProgressIndicator>(find.byType(LinearProgressIndicator))
          .value,
      isNull,
    );
  });

  testWidgets('Loading is a spinner', (tester) async {
    await tester.pumpWidget(_host((_) => const Loading(inset: true)));
    expect(find.byType(CircularProgressIndicator), findsOneWidget);
  });

  testWidgets('ProgressButton: a circle, then a ring that says how far', (
    tester,
  ) async {
    var taps = 0;
    Widget button(double? value) => _host(
      (_) => ProgressButton(
        tooltip: 'Pause',
        icon: Icons.pause_rounded,
        value: value,
        what: 'on this phone',
        onPressed: () => taps++,
      ),
    );
    await tester.pumpWidget(button(null));
    expect(find.byType(CircularProgressIndicator), findsNothing);
    await tester.tap(find.byTooltip('Pause'));
    expect(taps, 1);
    await tester.pumpWidget(button(0.426));
    expect(
      find.byWidgetPredicate(
        (w) => w is Semantics && w.properties.value == '42% on this phone',
      ),
      findsOneWidget,
    );
    CircularProgressIndicator ring() =>
        tester.widget(find.byType(CircularProgressIndicator));
    expect(ring().value, 0.426);
    await tester.pumpWidget(button(progressUnknown));
    expect(ring().value, isNull);
  });

  testWidgets('SampleButton: play, loading, stop', (tester) async {
    var taps = 0;
    Widget button({required bool playing, bool loading = false}) => _host(
      (_) => SampleButton(
        name: 'Heart',
        playing: playing,
        loading: loading,
        onPressed: () => taps++,
      ),
    );
    await tester.pumpWidget(button(playing: false));
    await tester.tap(find.byTooltip('Play Heart'));
    expect(taps, 1);
    await tester.pumpWidget(button(playing: true, loading: true));
    expect(find.byType(CircularProgressIndicator), findsOneWidget);
    await tester.pumpWidget(button(playing: true));
    expect(find.byTooltip('Stop Heart'), findsOneWidget);
    expect(find.byIcon(Icons.stop_rounded), findsOneWidget);
  });

  testWidgets('SectionHeader: a heading with its count, and a total at the '
      'end of a rule', (tester) async {
    final semantics = tester.ensureSemantics();
    await tester.pumpWidget(
      _host(
        (_) => const Column(
          children: [
            SectionHeader('All books', count: 12),
            SectionHeader('Listening', small: true),
            SectionHeader('On this phone', rule: true, trailing: Text('3 MB')),
          ],
        ),
      ),
    );
    expect(find.text('12'), findsOneWidget);
    expect(find.byType(Divider), findsOneWidget);
    expect(find.text('3 MB'), findsOneWidget);
    expect(find.byType(SectionTitle), findsNWidgets(3));
    expect(
      tester.getSemantics(find.text('Listening')),
      isSemantics(isHeader: true),
    );
    // Starts at the page's edge, not in the middle.
    expect(tester.getTopLeft(find.text('All books')).dx, 16);
    semantics.dispose();
  });

  testWidgets('SectionHeader with a rule: large text puts the total under '
      'the title', (tester) async {
    await tester.pumpWidget(
      _host(
        (_) => const MediaQuery(
          data: MediaQueryData(textScaler: TextScaler.linear(2)),
          child: SectionHeader('Saved', rule: true, trailing: Text('3 MB')),
        ),
      ),
    );
    expect(find.byType(Divider), findsNothing);
    expect(
      tester.getTopLeft(find.text('3 MB')).dy,
      greaterThan(tester.getTopLeft(find.text('Saved')).dy),
    );
  });

  testWidgets('ChoiceTile: the chosen one, and a menu from the whole row', (
    tester,
  ) async {
    var value = 15;
    await tester.pumpWidget(
      _host(
        (_) => StatefulBuilder(
          builder: (_, setState) => ChoiceTile<int>(
            title: 'Skip back',
            options: const {10: '10 seconds', 15: '15 seconds'},
            value: value,
            onChanged: (v) => setState(() => value = v),
          ),
        ),
      ),
    );
    expect(find.text('15 seconds'), findsOneWidget);
    expect(find.text('10 seconds'), findsNothing);
    await tester.tap(find.text('Skip back'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('10 seconds'));
    await tester.pumpAndSettle();
    expect(value, 10);
    expect(find.text('15 seconds'), findsNothing);

    // Back closes the menu and leaves the page.
    await tester.tap(find.text('Skip back'));
    await tester.pumpAndSettle();
    await tester.binding.handlePopRoute();
    await tester.pumpAndSettle();
    expect(find.text('15 seconds'), findsNothing);
    expect(find.text('Skip back'), findsOneWidget);
  });

  testWidgets('GroupCard holds rows', (tester) async {
    await tester.pumpWidget(
      _host((_) => const GroupCard(children: [ListTile(title: Text('Theme'))])),
    );
    expect(find.text('Theme'), findsOneWidget);
  });

  testWidgets('ItemRow: title, quiet line, lines, side and its own button', (
    tester,
  ) async {
    final hits = <String>[];
    await tester.pumpWidget(
      _host(
        (_) => ItemRow(
          cover: const SizedBox(
            width: ItemRow.coverWidth,
            height: ItemRow.coverHeight,
          ),
          title: 'Emma',
          meta: 'Jane Austen',
          lines: const [Text('It stopped')],
          side: const [Text('#2')],
          trailing: IconButton(
            tooltip: 'Options',
            icon: const Icon(Icons.more_vert_rounded),
            onPressed: () => hits.add('options'),
          ),
          onTap: () => hits.add('row'),
        ),
      ),
    );
    for (final s in ['Emma', 'Jane Austen', 'It stopped', '#2']) {
      expect(find.text(s), findsOneWidget);
    }
    await tester.tap(find.text('Emma'));
    await tester.tap(find.byTooltip('Options'));
    expect(hits, ['row', 'options']);
    // Nothing to say: no empty line.
    await tester.pumpWidget(
      _host((_) => const ItemRow(cover: SizedBox(), title: 'Emma', meta: '')),
    );
    expect(find.text(''), findsNothing);
  });

  testWidgets('ItemRow: with a large font the side goes under the text', (
    tester,
  ) async {
    for (final (scale, under) in [(1.0, false), (2.0, true)]) {
      await tester.pumpWidget(
        _host(
          (context) => MediaQuery(
            data: MediaQuery.of(
              context,
            ).copyWith(textScaler: TextScaler.linear(scale)),
            child: const ItemRow(
              cover: SizedBox(),
              title: 'Emma',
              side: [Text('45%')],
            ),
          ),
        ),
      );
      final title = tester.getRect(find.text('Emma'));
      final side = tester.getRect(find.text('45%'));
      expect(side.top >= title.bottom, under);
    }
  });

  testWidgets('ItemHeader: what a sheet is about', (tester) async {
    await tester.pumpWidget(
      _host(
        (_) => const ItemHeader(
          cover: SizedBox(),
          title: 'Emma',
          lines: [Text('Jane Austen'), Text('62% prepared')],
        ),
      ),
    );
    expect(find.text('Emma'), findsOneWidget);
    expect(find.text('62% prepared'), findsOneWidget);
  });
}
