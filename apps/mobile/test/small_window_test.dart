import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:kotoba_companion/player/player_controller.dart';
import 'package:kotoba_companion/player/player_screen.dart';
import 'package:kotoba_companion/player/player_store.dart';
import 'package:kotoba_companion/player/read_along_view.dart';
import 'package:kotoba_companion/player/small_window.dart';
import 'package:kotoba_companion/player/text_source.dart';
import 'package:kotoba_companion/protocol/book_text.dart';
import 'package:kotoba_companion/protocol/models.dart';
import 'package:kotoba_companion/protocol/text_models.dart';
import 'package:kotoba_companion/storage/download.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'player_test.dart' show FakeBackend;

const _channel = MethodChannel('app.kotoba.companion/small_window');

/// One long paragraph, so following it needs scrolling inside the chunk.
final _long = List.generate(40, (i) => 'This is sentence number $i.').join(' ');

/// A long book: [_parts] paragraphs of uneven length, 10 s each.
const _parts = 700;

class _Text implements TextSource {
  _Text({this.fail = false, this.long = false});
  final bool fail;
  final bool long;
  @override
  Future<List<TextChunk>> loadChunks() async => fail
      ? throw TextUnavailable()
      : long
      ? [
          for (var i = 0; i < _parts; i++)
            TextChunk(
              id: 'c$i',
              index: i,
              text: 'Part $i. ${'And so it went on and on. ' * (1 + i % 7)}',
            ),
        ]
      : [TextChunk(id: 'c1', index: 0, text: _long)];
  @override
  Future<List<ChunkWord>?> loadWords(String chunkId) async => null;
  @override
  Future<BookText?> loadBookText() async => null;
}

void main() {
  late List<Map<Object?, Object?>> sent;

  Future<void> fromAndroid(
    WidgetTester tester,
    String method,
    Object arg,
  ) async {
    await tester.binding.defaultBinaryMessenger.handlePlatformMessage(
      _channel.name,
      const StandardMethodCodec().encodeMethodCall(MethodCall(method, arg)),
      (_) {},
    );
    await tester.pump();
  }

  Future<(PlayerController, FakeBackend)> open(
    WidgetTester tester, {
    bool fail = false,
    bool long = false,
  }) async {
    sent = [];
    final messenger = tester.binding.defaultBinaryMessenger;
    messenger.setMockMethodCallHandler(_channel, (m) async {
      sent.add(m.arguments as Map);
      return true;
    });
    addTearDown(() => messenger.setMockMethodCallHandler(_channel, null));
    SharedPreferences.setMockInitialValues({});
    final b = FakeBackend()
      ..duration = Duration(seconds: long ? _parts * 10 : 40);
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
      timeline: long
          ? Timeline(
              exportId: 'e1',
              docId: 'd1',
              durationMs: _parts * 10000,
              chapters: const [],
              segments: [
                for (var i = 0; i < _parts; i++)
                  TimelineSegment('c$i', 's$i', i * 10000, i * 10000 + 9000),
              ],
            )
          : const Timeline(
              exportId: 'e1',
              docId: 'd1',
              durationMs: 40000,
              chapters: [],
              segments: [TimelineSegment('c1', 's1', 0, 40000)],
            ),
      textSource: _Text(fail: fail, long: long),
    );
    addTearDown(c.close);
    await c.init();
    tester.view.physicalSize = const Size(1080, 2400);
    tester.view.devicePixelRatio = 2.8125;
    addTearDown(tester.view.reset);
    await tester.pumpWidget(
      MaterialApp(
        builder: (_, child) => SmallWindowHost(child: child!),
        home: PlayerScreen(controller: c),
      ),
    );
    await tester.pump();
    await tester.pump();
    return (c, b);
  }

  Future<void> shrink(WidgetTester tester) async {
    await fromAndroid(tester, 'onMode', true);
    tester.view.physicalSize = const Size(600, 450); // 213 x 160 dp
    await tester.pump();
    await tester.pump();
    await tester.pump(const Duration(milliseconds: 400));
  }

  testWidgets('only a playing book with its text open may shrink', (
    tester,
  ) async {
    final (c, _) = await open(tester);
    expect(sent.last, {'auto': false, 'playing': false});
    await c.play();
    await tester.pump();
    expect(sent.last, {'auto': true, 'playing': true});
    await c.pause();
    await tester.pump();
    expect(sent.last, {'auto': false, 'playing': false});
    await c.play();
    await tester.pump();
    await tester.pumpWidget(const SizedBox()); // the player closes
    expect(sent.last, {'auto': false, 'playing': false});
    expect(smallWindow.controller, isNull);
    await c.pause();
  });

  testWidgets('the small window follows the spoken line, then goes back', (
    tester,
  ) async {
    final (c, b) = await open(tester);
    await c.play();
    await tester.pump();
    await shrink(tester);
    final small = find.byKey(const Key('small-player'));
    expect(small, findsOneWidget);
    expect(find.byKey(const Key('more-controls')), findsNothing); // offstage
    expect(tester.takeException(), isNull);

    Rect line() {
      final f = find.descendant(
        of: small,
        matching: find.byKey(const Key('sentence-highlight')),
      );
      final p = tester.widget<CustomPaint>(f).painter! as HighlightPainter;
      return p.sentence.first.shift(tester.getTopLeft(f));
    }

    final window = tester.getRect(small);
    expect(window.size, const Size(600 / 2.8125, 160));
    for (final ms in [10000, 20000, 33000]) {
      b.emitPosition(ms);
      for (var i = 0; i < 6; i++) {
        await tester.pump(const Duration(milliseconds: 100));
      }
      expect(line().top, greaterThanOrEqualTo(window.top), reason: '$ms');
      expect(line().bottom, lessThan(window.bottom), reason: '$ms');
    }

    await fromAndroid(tester, 'onMode', false);
    tester.view.physicalSize = const Size(1080, 2400);
    await tester.pump();
    await tester.pump(const Duration(milliseconds: 400));
    expect(small, findsNothing);
    expect(find.byKey(const Key('more-controls')), findsOneWidget);
    expect(tester.takeException(), isNull);
    await c.pause();
  });

  testWidgets('reading along: the extra controls are folded until asked for', (
    tester,
  ) async {
    const extra = ['seek', 'sleep', 'prev-chapter', 'next-chapter'];
    final (c, b) = await open(tester);
    b.emitPosition(20000);
    await tester.pump();
    await tester.pump();
    for (final k in extra) {
      expect(find.byKey(Key(k)), findsNothing, reason: k);
    }
    for (final k in [
      'speed',
      'skip-back',
      'play-pause',
      'skip-fwd',
      'reading-progress',
    ]) {
      expect(find.byKey(Key(k)), findsOneWidget, reason: k);
    }
    final folded = tester.getSize(find.byType(ReadAlongView)).height;
    await tester.tap(find.byKey(const Key('more-controls')));
    await tester.pump();
    await tester.pump(const Duration(milliseconds: 300));
    for (final k in extra) {
      expect(find.byKey(Key(k)), findsOneWidget, reason: k);
    }
    expect(
      tester.getSize(find.byType(ReadAlongView)).height,
      lessThan(folded - 60),
    );
    final at = c.positionMs;
    await tester.tap(find.byKey(const Key('skip-back')));
    await tester.pump();
    expect(c.positionMs, lessThan(at));
    await tester.tap(find.byKey(const Key('fewer-controls')));
    await tester.pump();
    await tester.pump(const Duration(milliseconds: 300));
    expect(find.byKey(const Key('sleep')), findsNothing);
    // A running sleep timer still shows with its button folded away.
    expect(find.byKey(const Key('sleep-running')), findsNothing);
    c.setSleepAfter(const Duration(minutes: 10));
    await tester.pump();
    expect(find.byKey(const Key('sleep-running')), findsOneWidget);
    expect(tester.takeException(), isNull);
    c.cancelSleep();
  });

  testWidgets('a book without its text has every control', (tester) async {
    await open(tester, fail: true);
    expect(find.byKey(const Key('skip-back')), findsOneWidget);
    expect(find.byKey(const Key('seek')), findsOneWidget);
    expect(find.byKey(const Key('fewer-controls')), findsNothing);
  });

  testWidgets('far into a long book the window opens on the spoken text', (
    tester,
  ) async {
    // Each frame here is one the phone would draw anyway; the window must
    // not need more of them (it used to search down from the top, frame by
    // frame, showing wrong text for seconds).
    final (c, b) = await open(tester, long: true);
    b.emitPosition(600 * 10000 + 2000);
    await c.play();
    for (var i = 0; i < 10; i++) {
      await tester.pump(const Duration(milliseconds: 50));
    }
    expect(find.textContaining('Part 600.'), findsOneWidget); // big player
    final small = find.byKey(const Key('small-player'));
    Finder spoken(int part) => find.descendant(
      of: small,
      matching: find.textContaining('Part $part.'),
    );
    await fromAndroid(tester, 'onMode', true);
    tester.view.physicalSize = const Size(600, 450);
    await tester.pump();
    await tester.pump();
    final window = tester.getRect(small);
    expect(spoken(600), findsOneWidget);
    expect(window.contains(tester.getCenter(spoken(600))), isTrue);
    // A jump far back while small (the notification's controls).
    b.emitPosition(120 * 10000 + 2000);
    await tester.pump();
    await tester.pump();
    expect(spoken(120), findsOneWidget);
    expect(window.contains(tester.getCenter(spoken(120))), isTrue);
    // Playing on, the next parts follow.
    for (final part in [121, 122, 123]) {
      b.emitPosition(part * 10000 + 2000);
      for (var i = 0; i < 6; i++) {
        await tester.pump(const Duration(milliseconds: 100));
      }
      expect(
        window.contains(tester.getTopLeft(spoken(part)) + const Offset(1, 8)),
        isTrue,
        reason: 'part $part',
      );
    }
    expect(tester.takeException(), isNull);
    await fromAndroid(tester, 'onMode', false);
    await c.pause();
  });

  testWidgets("Android's buttons on the window control the book", (
    tester,
  ) async {
    final (c, b) = await open(tester);
    b.emitPosition(20000);
    await c.play();
    await tester.pump();
    await shrink(tester);
    await fromAndroid(tester, 'onAction', 'pause');
    expect(c.playing, isFalse);
    expect(sent.last['playing'], isFalse); // the button turns into Play
    await fromAndroid(tester, 'onAction', 'play');
    expect(c.playing, isTrue);
    await fromAndroid(tester, 'onMode', false);
    await c.pause();
  });

  testWidgets('without text it shows the title', (tester) async {
    final (c, _) = await open(tester, fail: true);
    await c.play();
    await tester.pump();
    await shrink(tester);
    expect(
      find.descendant(
        of: find.byKey(const Key('small-player')),
        matching: find.text('Moby Dick'),
      ),
      findsOneWidget,
    );
    expect(tester.takeException(), isNull);
    await fromAndroid(tester, 'onMode', false);
    await c.pause();
  });
}
