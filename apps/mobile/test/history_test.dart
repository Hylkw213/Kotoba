import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:kotoba_companion/logic/history.dart';
import 'package:kotoba_companion/protocol/models.dart';
import 'package:kotoba_companion/widgets/doc_card.dart';

import 'widget_test.dart' show makeDeps, FakeApi;
import 'package:kotoba_companion/app.dart';
import 'package:kotoba_companion/state/app_state.dart';

DocSummary doc(
  String id, {
  double? progress,
  String? active,
  bool finished = false,
  String? pos,
  String status = 'ready',
  String title = 'T',
}) => DocSummary(
  id: id,
  title: title,
  filename: '$id.epub',
  format: 'epub',
  status: status,
  hasCover: false,
  readingProgress: progress,
  lastActiveAt: active,
  finished: finished,
  positionSentenceId: pos,
);

void main() {
  final now = DateTime.utc(2026, 11, 12, 12);

  group('DocSummary history parsing', () {
    test('parses fields', () {
      final d = DocSummary.fromJson({
        'id': 'a',
        'title': 't',
        'filename': 'a.epub',
        'status': 'ready',
        'reading_progress': 0.08,
        'finished': true,
        'last_active_at': '2026-11-10T12:00:00',
        'position_sentence_id': 's1',
      });
      expect(d.readingProgress, 0.08);
      expect(d.finished, isTrue);
      expect(d.lastActiveAt, '2026-11-10T12:00:00');
    });
    test('missing and null fields', () {
      final d = DocSummary.fromJson({
        'id': 'a',
        'filename': 'a.pdf',
        'reading_progress': null,
      });
      expect(d.readingProgress, isNull);
      expect(d.finished, isFalse);
      expect(d.lastActiveAt, isNull);
      expect(
        DocSummary.fromJson({'id': 'a', 'reading_progress': 1}).readingProgress,
        1.0,
      );
    });
  });

  test('formatRelativeTime', () {
    String f(Duration d) => formatRelativeTime(now.subtract(d), now);
    expect(f(const Duration(seconds: 20)), 'just now');
    expect(f(const Duration(minutes: 5)), '5 min ago');
    expect(f(const Duration(hours: 1)), '1 hour ago');
    expect(f(const Duration(hours: 5)), '5 hours ago');
    expect(f(const Duration(days: 1, hours: 3)), 'yesterday');
    expect(f(const Duration(days: 2)), '2 days ago');
    expect(f(const Duration(days: 65)), '2 months ago');
    expect(f(const Duration(days: 800)), '2 years ago');
    expect(
      formatRelativeTime(now.add(const Duration(hours: 1)), now),
      'just now',
    );
  });

  test('yesterday and days ago go by the calendar', () {
    final morning = DateTime(2026, 11, 12, 9);
    String f(DateTime d) => formatRelativeTime(d.toUtc(), morning);
    expect(f(DateTime(2026, 11, 11, 23)), '10 hours ago');
    expect(f(DateTime(2026, 11, 11, 8)), 'yesterday');
    expect(f(DateTime(2026, 11, 10, 10)), '2 days ago'); // 47 hours
    expect(f(DateTime(2026, 11, 9, 10)), '3 days ago');
  });

  test('historyLine / progressText', () {
    expect(
      historyLine(
        doc('a', progress: 0.08, active: '2026-11-10T12:00:00Z'),
        now,
      ),
      '8% read · 2 days ago',
    );
    expect(historyLine(doc('a', progress: 0.08), now), '8% read');
    expect(historyLine(doc('a'), now), 'Not started');
    expect(historyLine(doc('a', progress: 0), now), 'Not started');
    expect(progressText(doc('a', progress: 0.001)), '<1% read');
    expect(progressText(doc('a', finished: true)), 'Finished');
    expect(progressText(doc('a', pos: 's')), 'In progress');
    expect(shortProgress(doc('a', progress: 0.001)), '');
    expect(shortProgress(doc('a', progress: 0.08)), '8% read');
  });

  test('continueDocs orders by newest activity, phone vs desktop', () {
    final docs = [
      doc('old', progress: .5, active: '2026-11-01T00:00:00Z'),
      doc('desk', progress: .2, active: '2026-11-10T00:00:00Z'),
      doc('phone', progress: .1, active: '2026-11-02T00:00:00Z'),
      doc('untimed', progress: .3),
      doc('none'),
      doc('prep', progress: .3, status: 'extracting'),
    ];
    final r = continueDocs(
      docs,
      phoneTimes: {'phone': DateTime.utc(2026, 11, 11)},
      limit: 10,
    );
    expect([for (final d in r) d.id], ['phone', 'desk', 'old', 'untimed']);
    expect(continueDocs(docs, limit: 2).length, 2);
    expect(continueDocs([doc('none')]), isEmpty);
    // Finished: nothing to continue, unless it is listened to here again.
    final done = doc(
      'done',
      progress: 1,
      finished: true,
      active: '2026-11-10T00:00:00Z',
    );
    expect(continueDocs([done]), isEmpty);
    expect(
      continueDocs([done], phoneTimes: {'done': DateTime.utc(2026, 11, 11)}),
      hasLength(1),
    );
  });

  group('DocCard', () {
    Future<void> pump(WidgetTester t, DocSummary d) async {
      final deps = await makeDeps(ConnStatus.connected);
      await t.pumpWidget(
        MaterialApp(
          home: Deps(
            app: deps.app,
            downloads: deps.downloads,
            uploads: deps.uploads,
            tracker: deps.tracker,
            child: Scaffold(
              body: SizedBox(width: 320, child: DocCard(doc: d)),
            ),
          ),
        ),
      );
    }

    testWidgets('with history', (t) async {
      await pump(
        t,
        doc(
          'a',
          progress: 0.08,
          active: '2026-11-10T12:00:00Z',
          title: 'A very long book title ' * 6,
        ),
      );
      expect(find.text('8% read'), findsOneWidget);
      expect(t.takeException(), isNull);
    });

    testWidgets('without history', (t) async {
      await pump(t, doc('a'));
      expect(find.text('Not started'), findsOneWidget);
    });
  });

  testWidgets('library shows Continue first, then all books', (t) async {
    t.view.physicalSize = const Size(800, 2400);
    t.view.devicePixelRatio = 1;
    addTearDown(t.view.reset);
    final deps = await makeDeps(ConnStatus.connected);
    deps.app.api = _HistApi();
    // On this phone, so in the Library.
    await deps.downloads.library.addAll(await _HistApi().listDocs());
    await t.pumpWidget(KotobaApp(deps: deps));
    await t.pumpAndSettle();
    await t.tap(
      find.descendant(
        of: find.byType(NavigationBar),
        matching: find.text('Library'),
      ),
    );
    await t.pumpAndSettle();
    expect(find.text('Continue'), findsOneWidget);
    expect(find.text('All books'), findsOneWidget);
    // Continue is a horizontal rail: Beta (newer) left of Alpha, both above
    // "All books"; Gamma (no history) only appears in the full list.
    expect(find.byKey(const Key('continue-rail')), findsOneWidget);
    final rail = find.byKey(const Key('continue-rail'));
    Offset railPos(String title) =>
        t.getTopLeft(find.descendant(of: rail, matching: find.text(title)));
    expect(railPos('Beta').dx, lessThan(railPos('Alpha').dx));
    expect(
      railPos('Alpha').dy,
      lessThan(t.getTopLeft(find.text('All books')).dy),
    );
    expect(find.text('Gamma'), findsOneWidget);
    expect(
      t.getTopLeft(find.text('Gamma')).dy,
      greaterThan(t.getTopLeft(find.text('All books')).dy),
    );
    expect(find.text('Not started'), findsOneWidget);
    // The rail lists them again in All books, with progress lines.
    expect(find.text('Alpha'), findsNWidgets(2));
    // Two in the grid and two under the Continue covers, the same words.
    expect(find.textContaining('%'), findsNWidgets(4));
    expect(find.textContaining('% read'), findsNWidgets(4));
    // Under an audio filter, the heading says which books follow (#344).
    await t.tap(find.byKey(const Key('audio-filter')));
    await t.pumpAndSettle();
    await t.tap(find.byKey(const Key('dropdown-chip-AudioFilter.partial')));
    await t.pumpAndSettle();
    expect(find.text('All books'), findsNothing);
    expect(find.text('Partial audio'), findsOneWidget);
  });
}

class _HistApi extends FakeApi {
  @override
  Future<List<DocSummary>> listDocs() async => [
    doc('a', progress: .1, active: '2026-11-01T00:00:00Z', title: 'Alpha'),
    doc('b', progress: .5, active: '2026-11-10T00:00:00Z', title: 'Beta'),
    doc('c', title: 'Gamma'),
  ];
}
