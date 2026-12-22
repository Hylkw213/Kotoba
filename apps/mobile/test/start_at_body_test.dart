import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:kotoba_companion/player/logic/left_off.dart';
import 'package:kotoba_companion/player/logic/stream_plan.dart';
import 'package:kotoba_companion/player/logic/timeline_map.dart';
import 'package:kotoba_companion/protocol/models.dart';
import 'package:kotoba_companion/protocol/stream_source.dart';
import 'package:kotoba_companion/screens/settings_screen.dart';
import 'package:kotoba_companion/state/app_state.dart';
import 'package:kotoba_companion/state/chunk_downloader.dart';
import 'package:kotoba_companion/storage/chunk_store.dart';
import 'package:kotoba_companion/storage/stores.dart';
import 'package:shared_preferences/shared_preferences.dart';

DocSummary doc({String? pos, String? start}) => DocSummary(
  id: 'd',
  title: 't',
  filename: 'f',
  format: 'epub',
  status: 'ready',
  hasCover: false,
  positionSentenceId: pos,
  positionOffsetS: pos == null ? 0 : 0.5,
  startSentenceId: start,
  startChapterId: start == null ? null : 'ch1',
);

StreamChunk chunk(int i) => StreamChunk(
  id: 'c$i',
  index: i,
  sentenceIds: ['s${i}a', 's${i}b'],
  textLength: 10,
);

class FakeApp extends AppState {
  FakeApp(SharedPreferences p)
    : super(
        desktopStore: DesktopStore(p),
        credentialStore: MemoryCredentialStore(),
      );
  bool online = true;
  @override
  bool get isConnected => online;
  @override
  bool get isPaired => true;
  void ping() => notifyListeners();
}

void main() {
  test('DocSummary parses start fields, tolerates absence', () {
    final d = DocSummary.fromJson({
      'id': 'a',
      'start_sentence_id': 's3',
      'start_chapter_id': 'ch2',
    });
    expect(d.startSentenceId, 's3');
    expect(d.startChapterId, 'ch2');
    final old = DocSummary.fromJson({'id': 'a'});
    expect(old.startSentenceId, isNull);
    expect(old.resumeSentenceId, isNull);
  });

  test('resume: saved position wins, else the start at offset 0', () {
    expect(doc(pos: 's1a', start: 's3a').resumeSentenceId, 's1a');
    expect(doc(pos: 's1a', start: 's3a').resumeOffsetS, 0.5);
    expect(doc(start: 's3a').resumeSentenceId, 's3a');
    expect(doc(start: 's3a').resumeOffsetS, 0);
  });

  test('streamStartMs / desktopStartMs fall back to the start', () {
    final chunks = [for (var i = 0; i < 5; i++) chunk(i)];
    final b = StreamBook.playable(chunks, List<double?>.filled(5, 2.0));
    final map = TimelineMap(
      StreamTimeline(b.chunks, b.durationsS).toTimeline('d'),
    );
    expect(streamStartMs(map, doc()), 0);
    expect(streamStartMs(map, doc(start: 's2a')), 4000);
    expect(streamStartMs(map, doc(pos: 's1a', start: 's2a')), 2500);
    expect(
      desktopStartMs(
        map: map,
        doc: doc(start: 's2a'),
        localMs: null,
        localUpdatedAt: null,
      ),
      4000,
    );
  });

  test('manifest keeps the start for offline use', () {
    final m = BookManifest(
      docId: 'd',
      title: 't',
      engineId: 'e',
      voiceId: 'v',
      chunks: [chunk(0), chunk(1)],
      startSentenceId: 's1a',
      startChapterId: 'ch1',
    );
    final back = BookManifest.fromJson(m.toJson());
    expect(back.startSentenceId, 's1a');
    expect(back.toDoc().resumeSentenceId, 's1a');
    expect(
      BookManifest.fromJson(
        {...m.toJson()}..remove('start_sentence_id'),
      ).startSentenceId,
      isNull,
    );
  });

  test('download order begins at the start chunk', () {
    final chunks = [for (var i = 0; i < 4; i++) chunk(i)];
    final order = BookDownloader.fetchOrder(chunks, 2);
    expect([for (final c in order) c.index], [2, 3, 0, 1]);
  });

  group('settings switch', () {
    Future<(FakeApp, List<bool>)> pump(
      WidgetTester t, {
      bool online = true,
      bool fail = false,
      Map<String, Object> prefs = const {'start_at_body': false},
    }) async {
      SharedPreferences.setMockInitialValues(prefs);
      final app = FakeApp(await SharedPreferences.getInstance())
        ..online = online;
      final saved = <bool>[];
      await t.pumpWidget(
        MaterialApp(
          home: Scaffold(
            body: StartAtBodyTile(
              app: app,
              save: (v) async {
                if (fail) throw Exception('x');
                saved.add(v);
              },
            ),
          ),
        ),
      );
      await t.pump();
      return (app, saved);
    }

    SwitchListTile tile(WidgetTester t) =>
        t.widget(find.byKey(const Key('start-at-body')));

    testWidgets('shows the cached value and writes toggles', (t) async {
      final (_, saved) = await pump(t);
      expect(find.text('Start books at the first chapter'), findsOneWidget);
      expect(tile(t).value, isFalse); // the cached desktop value
      await t.tap(find.byKey(const Key('start-at-body')));
      await t.pump();
      expect(saved, [true]);
    });

    testWidgets('defaults on', (t) async {
      await pump(t, prefs: const {});
      expect(tile(t).value, isTrue);
    });

    testWidgets('changeable while not connected', (t) async {
      final (_, saved) = await pump(t, online: false);
      expect(tile(t).onChanged, isNotNull);
      expect(find.textContaining('Connect to your computer'), findsNothing);
      await t.tap(find.byKey(const Key('start-at-body')));
      await t.pump();
      expect(saved, [true]);
    });

    testWidgets('a change offline is saved and shown as pending', (t) async {
      final (app, _) = await pump(t, online: false);
      await app.setStartAtBody(true);
      await t.pump();
      expect(tile(t).value, isTrue);
      expect(app.pendingSettings, {'start_at_body'});
      expect(
        find.textContaining('sent to your computer when in reach'),
        findsOneWidget,
      );
    });

    testWidgets('a failed save says so', (t) async {
      await pump(t, fail: true);
      await t.tap(find.byKey(const Key('start-at-body')));
      await t.pump();
      await t.pump();
      expect(find.text("Couldn't save this setting"), findsOneWidget);
    });
  });
}
