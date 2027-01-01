// Reading settings: the "Aa" sheet, the theme and the highlight (#100).
import 'package:flutter/material.dart';
import 'package:flutter/rendering.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:kotoba_companion/app.dart';
import 'package:kotoba_companion/player/player_controller.dart';
import 'package:kotoba_companion/player/player_screen.dart';
import 'package:kotoba_companion/player/player_store.dart';
import 'package:kotoba_companion/player/read_along_view.dart';
import 'package:kotoba_companion/player/reading_sheet.dart';
import 'package:kotoba_companion/player/text_source.dart';
import 'package:kotoba_companion/protocol/book_text.dart';
import 'package:kotoba_companion/protocol/models.dart';
import 'package:kotoba_companion/protocol/text_models.dart';
import 'package:kotoba_companion/screens/settings_screen.dart';
import 'package:kotoba_companion/state/app_state.dart';
import 'package:kotoba_companion/state/reading_settings.dart';
import 'package:kotoba_companion/storage/download.dart';
import 'package:kotoba_companion/theme/kotoba_theme.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'player_test.dart' show FakeBackend;
import 'widget_test.dart' show makeDeps;

/// 30 paragraphs of 12 sentences, 60 s each.
const _parts = 30, _perPart = 12;
String _part(int i) => [
  for (var s = 0; s < _perPart; s++) 'Part $i has its line $s right here.',
].join(' ');

class _Text implements TextSource {
  @override
  Future<List<TextChunk>> loadChunks() async => [
    for (var i = 0; i < _parts; i++)
      TextChunk(id: 'c$i', index: i, text: _part(i)),
  ];

  /// Every word of the paragraph, evenly over its minute.
  @override
  Future<List<ChunkWord>?> loadWords(String chunkId) async {
    final text = _part(int.parse(chunkId.substring(1)));
    final words = RegExp(r'\S+').allMatches(text).toList();
    final each = 60 / words.length;
    return [
      for (final (i, w) in words.indexed)
        ChunkWord(i * each, (i + 1) * each, w.start, w.end),
    ];
  }

  @override
  Future<BookText?> loadBookText() async => null;
}

void main() {
  late Deps base;
  late ReadingPrefs prefs;

  Future<(PlayerController, FakeBackend)> open(
    WidgetTester t, {
    double fontScale = 1,
    Size size = const Size(360, 800),
    ReadingSettings? reading,
  }) async {
    base = await makeDeps(ConnStatus.connected);
    prefs = ReadingPrefs(await SharedPreferences.getInstance());
    if (reading != null) prefs.reading = reading;
    final b = FakeBackend()..duration = const Duration(minutes: _parts);
    final c = PlayerController(
      download: Download(
        exportId: 'e1',
        docId: 'd1',
        docTitle: 'Moby Dick',
        format: 'm4b',
        filename: 'm.m4b',
        path: '/nonexistent/m.m4b',
        sizeBytes: 1,
        downloadedAt: DateTime(2026),
      ),
      backend: b,
      store: PlayerStore(await SharedPreferences.getInstance()),
      timeline: Timeline(
        exportId: 'e1',
        docId: 'd1',
        durationMs: _parts * 60000,
        chapters: const [],
        segments: [
          for (var i = 0; i < _parts; i++)
            TimelineSegment('c$i', 's$i', i * 60000, (i + 1) * 60000),
        ],
      ),
      textSource: _Text(),
    );
    addTearDown(c.close);
    await c.init();
    t.view.devicePixelRatio = 1;
    t.view.physicalSize = size;
    t.platformDispatcher.textScaleFactorTestValue = fontScale;
    addTearDown(t.view.reset);
    addTearDown(t.platformDispatcher.clearTextScaleFactorTestValue);
    await t.pumpWidget(
      Deps(
        app: base.app,
        downloads: base.downloads,
        uploads: base.uploads,
        tracker: base.tracker,
        reading: prefs,
        child: ListenableBuilder(
          listenable: prefs,
          builder: (_, _) => MaterialApp(
            debugShowCheckedModeBanner: false,
            theme: kotobaTheme(Brightness.light),
            darkTheme: kotobaTheme(Brightness.dark),
            themeMode: prefs.theme,
            home: PlayerScreen(controller: c),
          ),
        ),
      ),
    );
    await t.pumpAndSettle();
    return (c, b);
  }

  final highlight = find.byKey(const Key('sentence-highlight'));
  HighlightPainter painter(WidgetTester t) =>
      t.widget<CustomPaint>(highlight).painter! as HighlightPainter;
  RenderParagraph paragraph(WidgetTester t) => t.renderObject(
    find.descendant(of: highlight, matching: find.byType(RichText)),
  );
  TextStyle style(WidgetTester t) =>
      (paragraph(t).text as TextSpan).children!.single.style!;

  Future<void> at(WidgetTester t, FakeBackend b, int ms) async {
    b.emitPosition(ms);
    for (var i = 0; i < 4; i++) {
      await t.pump();
    }
    await t.pumpAndSettle();
  }

  /// The spoken word is inside the text's pane.
  void expectInView(WidgetTester t, String reason) {
    final word = painter(t).word.first.shift(t.getTopLeft(highlight));
    final pane = t.getRect(find.byKey(const Key('read-along-list')));
    expect(word.top, greaterThanOrEqualTo(pane.top), reason: reason);
    expect(word.bottom, lessThanOrEqualTo(pane.bottom), reason: reason);
  }

  group('settings', () {
    test('what is stored comes back; anything unknown is the default', () {
      const s = ReadingSettings(
        size: 150,
        spacing: LineSpacing.open,
        font: ReadingFont.serif,
        highlightWord: false,
        strength: HighlightStrength.strong,
      );
      SharedPreferences.setMockInitialValues({});
      expect(
        ReadingSettings.parse(
          '{"size":150,"spacing":"open","font":"serif",'
          '"highlightWord":false,"strength":"strong"}',
        ),
        s,
      );
      for (final raw in [null, '', 'x', '[]', '{"size":"big","font":7}']) {
        expect(ReadingSettings.parse(raw), const ReadingSettings());
      }
      expect(ReadingSettings.parse('{"size":900}').size, 200);
    });

    test('a change survives a restart', () async {
      SharedPreferences.setMockInitialValues({});
      final p = await SharedPreferences.getInstance();
      ReadingPrefs(p)
        ..reading = const ReadingSettings(size: 130, highlightSentence: false)
        ..theme = ThemeMode.dark;
      final again = ReadingPrefs(p);
      expect(again.reading.size, 130);
      expect(again.reading.highlightSentence, isFalse);
      expect(again.theme, ThemeMode.dark);
      again.reset();
      expect(ReadingPrefs(p).isDefault, isTrue);
    });

    test('strong: 3:1 with the page, its text stays readable', () {
      double ratio(Color a, Color b) {
        final x = a.computeLuminance(), y = b.computeLuminance();
        return x > y ? (x + .05) / (y + .05) : (y + .05) / (x + .05);
      }

      for (final b in Brightness.values) {
        final cs = kotobaTheme(b).colorScheme;
        final bg = sentenceHighlight(cs, HighlightStrength.strong);
        expect(ratio(bg, cs.surface), greaterThanOrEqualTo(3), reason: '$b');
        expect(ratio(bg, cs.onSurface), greaterThanOrEqualTo(4.5));
        final (word, _) = wordHighlight(cs, HighlightStrength.strong);
        expect(ratio(word, cs.surface), greaterThanOrEqualTo(3));
        expect(ratio(word, bg), greaterThanOrEqualTo(3));
      }
    });
  });

  group('the theme', () {
    testWidgets('a chosen theme is there in the first frame, and tells '
        'Android', (t) async {
      final sent = <Object?>[];
      const channel = MethodChannel('app.kotoba.companion/platform');
      final messenger = t.binding.defaultBinaryMessenger;
      messenger.setMockMethodCallHandler(channel, (m) async {
        if (m.method == 'nightMode') sent.add((m.arguments as Map)['mode']);
        return null;
      });
      addTearDown(() => messenger.setMockMethodCallHandler(channel, null));
      final d = await makeDeps(ConnStatus.searching);
      SharedPreferences.setMockInitialValues({'theme_mode': 'dark'});
      final p = ReadingPrefs(await SharedPreferences.getInstance());
      await t.pumpWidget(
        KotobaApp(
          deps: Deps(
            app: d.app,
            downloads: d.downloads,
            uploads: d.uploads,
            tracker: d.tracker,
            reading: p,
            child: const SizedBox(),
          ),
        ),
      );
      Brightness now() =>
          Theme.of(t.element(find.byType(Scaffold).first)).brightness;
      expect(now(), Brightness.dark); // the phone itself is light
      p.theme = ThemeMode.system;
      await t.pumpAndSettle();
      expect(now(), Brightness.light);
      expect(sent, ['system']);
    });

    testWidgets('Settings has it too', (t) async {
      SharedPreferences.setMockInitialValues({});
      final p = ReadingPrefs(await SharedPreferences.getInstance());
      await t.pumpWidget(
        MaterialApp(
          home: Material(child: ThemeTile(prefs: p)),
        ),
      );
      await t.tap(find.byKey(const Key('theme-pick')));
      await t.pumpAndSettle();
      await t.tap(find.text('Dark').last);
      await t.pumpAndSettle();
      expect(p.theme, ThemeMode.dark);
    });
  });

  group('the text', () {
    testWidgets('looks as before without any setting', (t) async {
      await open(t);
      final cs = kotobaTheme(Brightness.light).colorScheme;
      final s = style(t), p = painter(t);
      expect((s.fontSize, s.height, s.fontFamily), (16, 1.6, 'Roboto'));
      expect(p.sentenceColor, cs.onSurface.withValues(alpha: 0.11));
      expect((p.wordColor, p.wordLine), (cs.onSurfaceVariant, 1));
    });

    testWidgets('every control of the sheet applies at once', (t) async {
      await open(t);
      await t.tap(find.byKey(const Key('reading-settings')));
      await t.pumpAndSettle();
      Future<void> tap(String key) async {
        await t.ensureVisible(find.byKey(Key(key)));
        await t.pumpAndSettle();
        await t.tap(find.byKey(Key(key)));
        await t.pumpAndSettle();
      }

      await tap('text-larger');
      await tap('text-larger');
      expect(style(t).fontSize, closeTo(19.2, 0.01));
      await tap('text-smaller');
      expect(style(t).fontSize, closeTo(17.6, 0.01));
      await tap('Spacing-open');
      expect(style(t).height, 2);
      await tap('Font-serif');
      expect(style(t).fontFamily, 'serif');
      await tap('Strength-strong');
      expect(
        painter(t).sentenceColor,
        kotobaTheme(Brightness.light).colorScheme.outline,
      );
      expect(painter(t).wordLine, 3);
      await tap('Theme-dark');
      expect(
        painter(t).sentenceColor,
        kotobaTheme(Brightness.dark).colorScheme.outline,
      );
      await tap('highlight-sentence');
      expect(painter(t).sentenceColor, isNull);
      expect(painter(t).wordColor, isNotNull);
      await tap('highlight-word');
      expect(painter(t).wordColor, isNull);
      expect(
        t
            .widget<ChoiceChip>(find.byKey(const Key('Strength-subtle')))
            .onSelected,
        isNull,
      );
      await tap('reading-reset');
      expect(prefs.isDefault, isTrue);
      expect(style(t).fontSize, 16);
    });

    testWidgets('the sheet and the app bar fit at the largest font', (t) async {
      await open(t, fontScale: 2, size: const Size(320, 640));
      await t.tap(find.byKey(const Key('reading-settings')));
      await t.pumpAndSettle();
      expect(find.byType(ReadingSheet), findsOneWidget);
      await t.ensureVisible(find.byKey(const Key('reading-reset')));
      await t.pumpAndSettle();
      expect(t.takeException(), isNull);
    });

    for (final (name, look, scale) in [
      ('default', const ReadingSettings(), 1.0),
      ('smallest', const ReadingSettings(size: 80), 1.0),
      (
        'largest with the largest Android font',
        const ReadingSettings(
          size: 200,
          spacing: LineSpacing.open,
          font: ReadingFont.serif,
        ),
        2.0,
      ),
    ]) {
      testWidgets('$name: highlight and tap are on the letters, and the '
          'spoken word stays in view', (t) async {
        final (c, b) = await open(t, reading: look, fontScale: scale);
        for (var ms = 20 * 60000 + 500; ms < 22 * 60000; ms += 4000) {
          await at(t, b, ms);
          expectInView(t, '$ms');
        }
        // The painted places are those of the text on screen.
        final text = paragraph(t).text.toPlainText();
        final p = painter(t);
        final s = text.indexOf('Part 21 has its line 11');
        final drawn = lineRects([
          for (final box in paragraph(t).getBoxesForSelection(
            TextSelection(baseOffset: s, extentOffset: text.length),
          ))
            box.toRect(),
        ]);
        expect(p.sentence, hasLength(drawn.length));
        for (final (i, r) in drawn.indexed) {
          expect((r.topLeft - p.sentence[i].topLeft).distance, lessThan(0.5));
          expect(
            (r.bottomRight - p.sentence[i].bottomRight).distance,
            lessThan(0.5),
          );
        }
        // A tap on the spoken sentence goes to its start.
        await t.tapAt(p.word.first.center + t.getTopLeft(highlight));
        await t.pump(const Duration(milliseconds: 100));
        final word = text.substring(0, s).split(' ').length - 1;
        final words = text.split(' ').length;
        expect(c.positionMs, closeTo(21 * 60000 + word / words * 60000, 60));
      });
    }

    testWidgets('a layout change keeps the spoken word in view', (t) async {
      final (_, b) = await open(t);
      await at(t, b, 20 * 60000 + 50000);
      expectInView(t, 'before');
      // Steps far apart: the paragraph is not among those laid out.
      for (final look in const [
        ReadingSettings(size: 200, spacing: LineSpacing.open),
        ReadingSettings(size: 80, spacing: LineSpacing.compact),
        ReadingSettings(font: ReadingFont.serif),
      ]) {
        prefs.reading = look;
        await t.pumpAndSettle();
        expectInView(t, '${look.toJson()}');
      }
    });

    testWidgets('scrolled away, a change does not pull the text back', (
      t,
    ) async {
      final (c, b) = await open(t);
      await c.play();
      await c.pause();
      await at(t, b, 60000);
      await t.drag(
        find.byKey(const Key('read-along-list')),
        const Offset(0, -300),
      );
      await t.pumpAndSettle();
      prefs.reading = const ReadingSettings(size: 120);
      await t.pumpAndSettle();
      expect(find.byKey(const Key('back-to-current')), findsOneWidget);
    });
  });
}
