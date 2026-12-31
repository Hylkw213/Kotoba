// #215: a player that stays "playing" without moving (just_audio at the end
// of a file, #214) must not keep re-saving or re-pushing its place.
import 'package:flutter/widgets.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:kotoba_companion/player/logic/phone_clock.dart';
import 'package:kotoba_companion/player/logic/sync_decision.dart';
import 'package:kotoba_companion/player/logic/timeline_map.dart';
import 'package:kotoba_companion/player/player_store.dart';
import 'package:kotoba_companion/protocol/kotoba_api.dart';
import 'package:kotoba_companion/protocol/models.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'player_test.dart' show FakeApi, FakeBackend, makeController, openScreen;

void main() {
  testWidgets('an unchanged place is saved and pushed once, not on every '
      'tick', (tester) async {
    final b = FakeBackend();
    final api = FakeApi();
    final c = await makeController(b, api: api);
    final prefs = await SharedPreferences.getInstance();
    await c.play();
    b.emitPosition(29900); // the end of the file; "playing" stays true
    await tester.pump(const Duration(minutes: 1, seconds: 1));
    final puts = api.puts.length;
    expect(puts, greaterThan(0));
    final saved = prefs.getString('player.pos.e1');
    expect(saved, isNotNull);

    // The computer's place is moved meanwhile; minutes go by.
    for (var i = 0; i < 5; i++) {
      await tester.pump(const Duration(minutes: 1));
    }
    expect(api.puts, hasLength(puts)); // nothing pushed over it
    // Same place, same save time: the phone doesn't look newer.
    expect(prefs.getString('player.pos.e1'), saved);

    // A real move is saved and pushed again.
    await c.seekTo(15000);
    await tester.pump(const Duration(minutes: 1));
    expect(api.puts.length, greaterThan(puts));
    expect(prefs.getString('player.pos.e1'), isNot(saved));
    await c.pause();
  });

  testWidgets('a sentence tapped while paused is sent when the player closes', (
    tester,
  ) async {
    final api = FakeApi();
    final c = await makeController(FakeBackend(), api: api);
    await openScreen(tester, c);
    await c.seekTo(5000);
    expect(api.puts, isEmpty);
    await tester.pumpWidget(const SizedBox());
    await tester.pump();
    expect(api.puts, hasLength(1));
  });

  testWidgets('a sentence tapped while paused is as old as the tap when it is '
      'sent later, unless it was played from', (tester) async {
    var now = DateTime(2026, 12, 31, 10);
    final b = FakeBackend();
    final c = await makeController(b, now: () => now); // no computer
    final store = PlayerStore(await SharedPreferences.getInstance());
    final tapped = now;
    await c.seekTo(5000);
    now = now.add(const Duration(minutes: 5));
    c.onBackground();
    await tester.pump();
    expect(store.pending().single.atMs, tapped.millisecondsSinceEpoch);
    await c.seekTo(15000);
    await c.play();
    await tester.pump();
    b.emitPosition(20000);
    now = now.add(const Duration(minutes: 5));
    await c.pause();
    await tester.pump();
    expect(store.pending().single.atMs, now.millisecondsSinceEpoch);
  });

  testWidgets('a place sent long after the pause is as old as the pause', (
    tester,
  ) async {
    var now = DateTime(2026, 12, 31, 10);
    final b = FakeBackend();
    final c = await makeController(b, now: () => now); // no computer
    final store = PlayerStore(await SharedPreferences.getInstance());
    await c.play();
    await tester.pump();
    b.emitPosition(5000);
    await c.pause();
    await tester.pump();
    final paused = now;
    await store.clearAllPending();
    now = now.add(const Duration(minutes: 30));
    b.emitPosition(13000); // named otherwise once the text is there
    c.onBackground();
    await tester.pump();
    expect(store.pending().single.atMs, paused.millisecondsSinceEpoch);
  });

  testWidgets(
    'what is heard without the computer is kept to be sent, also when '
    'Android ends the app while it plays',
    (tester) async {
      final b = FakeBackend();
      final c = await makeController(b); // no computer
      await c.play();
      b.emitPosition(13000);
      await tester.pump(const Duration(seconds: 6));
      final store = PlayerStore(await SharedPreferences.getInstance());
      final kept = store.pending().single;
      expect((kept.docId, kept.sentenceId, kept.offsetS), ('d1', 's3', 1.0));
      await c.pause();
    },
  );

  testWidgets('a place picked again is sent again', (tester) async {
    final api = FakeApi();
    final c = await makeController(FakeBackend(), api: api);
    await c.seekTo(5000);
    c.onBackground();
    await tester.pump();
    c.onBackground(); // nothing new
    await tester.pump();
    expect(api.puts, hasLength(1));
    await c.seekTo(5000); // the desktop can have moved meanwhile
    c.onBackground();
    await tester.pump();
    expect(api.puts, hasLength(2));
  });

  test('a clock corrected a little back still goes up; one set back is '
      'followed', () {
    final t = DateTime(2030);
    expect(risingTime(t), t);
    expect(
      risingTime(t.subtract(const Duration(seconds: 10))).isAfter(t),
      isTrue,
    );
    final later = t.add(const Duration(seconds: 1));
    expect(risingTime(later), later);
    final hourBack = t.subtract(const Duration(hours: 1));
    expect(risingTime(hourBack), hourBack);
  });

  test(
    "an answer held up on the way doesn't look like a clock that is off",
    () {
      final t = DateTime(2030);
      DateTime at(int s) => t.add(Duration(seconds: s));
      const zero = Duration.zero;
      // Stamped 1 s after it was asked for, here 15 s later.
      expect(clockAhead(zero, at(1), t, at(16)), zero);
      // Asked for 15 s before it got there.
      expect(clockAhead(zero, at(15), t, at(16)), zero);
      // An hour ahead, by a quick answer; a slow one leaves that alone.
      final hour = clockAhead(zero, at(3600), t, at(0));
      expect(hour, const Duration(hours: 1));
      expect(clockAhead(hour, at(3601), t, at(16)), hour);
      // Set right again.
      expect(clockAhead(hour, t, t, t).inSeconds, lessThan(5));
      // An hour behind.
      expect(clockAhead(zero, at(-3600), t, t).inSeconds, closeTo(-3600, 1));
    },
  );

  test('a place picked earlier but sent now leaves the newer one', () async {
    SharedPreferences.setMockInitialValues({});
    final store = PlayerStore(await SharedPreferences.getInstance());
    PendingPosition at(String s, int ms) =>
        PendingPosition(docId: 'd1', sentenceId: s, offsetS: 0, atMs: ms);
    final now = DateTime.now().millisecondsSinceEpoch;
    await store.savePending(at('s2', now));
    await store.savePending(at('s1', now - 60000));
    expect(store.pending().single.sentenceId, 's2');
    await store.savePending(at('s3', now + 1));
    expect(store.pending().single.sentenceId, 's3');
    // Started again, and the clock was corrected a little back.
    await PlayerStore(
      await SharedPreferences.getInstance(),
    ).savePending(at('s0', now - 20000));
    expect(store.pending().single.sentenceId, 's0');
    // The clock was an hour ahead until now.
    await store.savePending(at('s4', now + 3600000));
    await store.savePending(at('s5', now));
    expect(store.pending().single.sentenceId, 's5');
  });

  test('only the very place that was sent is cleared', () async {
    SharedPreferences.setMockInitialValues({});
    final store = PlayerStore(await SharedPreferences.getInstance());
    PendingPosition at(String s, int ms) =>
        PendingPosition(docId: 'd1', sentenceId: s, offsetS: 0, atMs: ms);
    final now = DateTime.now().millisecondsSinceEpoch;
    // Another place of the same pause, while the first was being sent.
    await store.savePending(at('s1', now));
    await store.savePending(at('s2', now));
    await store.clearPending(at('s1', now));
    expect(store.pending().single.sentenceId, 's2');
    // An older one: the clock was set back meanwhile.
    await store.clearPending(at('s3', now + 3600000));
    expect(store.pending().single.sentenceId, 's2');
    await store.clearPending(at('s2', now));
    expect(store.pending(), isEmpty);
  });

  test('another voice starts at the sentence that was being read', () async {
    SharedPreferences.setMockInitialValues({});
    final store = PlayerStore(await SharedPreferences.getInstance());
    await store.savePosition(
      'e',
      1000,
      DateTime(2026),
      sentenceId: 's2',
      offsetS: 1,
      said: 's1',
    );
    expect(store.position('e')!.sentenceId, 's2');
    await store.toSentenceStart('e');
    expect(store.position('e')!.sentenceId, 's1');
  });

  test('a place in the rest of a split sentence is found again', () {
    const first = TimelineSegment(
      'c0',
      's0',
      0,
      10000,
      sentenceIds: ['s0', 's1'],
    );
    const rest = TimelineSegment(
      'c1',
      's1',
      10000,
      20000,
      sentenceIds: ['s1', 's2'],
    );
    const next = TimelineSegment(
      'c2',
      's2',
      20000,
      30000,
      sentenceIds: ['s2', 's3'],
    );
    final m = TimelineMap(
      const Timeline(
        exportId: 'e1',
        docId: 'd1',
        durationMs: 30000,
        chapters: [],
        segments: [first, rest, next],
      ),
    );
    expect(m.anchorSentence(first, 's1'), 's1');
    expect(m.anchorSentence(rest, 's1'), 's2');
    expect(m.msForSentence(m.anchorSentence(rest, 's1'), 3), 13000);
    // s3 is the last sentence: naming it would mean the book is read.
    expect(m.anchorSentence(next, 's2'), 's2');
  });
}
