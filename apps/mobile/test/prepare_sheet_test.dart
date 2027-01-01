import 'dart:typed_data';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:kotoba_companion/app.dart';
import 'package:kotoba_companion/logic/prepare_estimate.dart';
import 'package:kotoba_companion/protocol/models.dart';
import 'package:kotoba_companion/state/app_state.dart';
import 'package:kotoba_companion/state/download_manager.dart';
import 'package:kotoba_companion/widgets/prepare_sheet.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'player_test.dart' show FakeBackend;
import 'widget_test.dart' show FakeApi, makeDeps, showComputer;

DocSummary book(
  String id, {
  String title = 'T',
  String? engine = 'kokoro',
  String? voice = 'af_heart',
  int? words = 15500, // 100 min of audio
  String? language = 'en',
  String status = 'ready',
  double speed = 1,
}) => DocSummary(
  id: id,
  title: title,
  filename: '$id.epub',
  format: 'epub',
  status: status,
  hasCover: false,
  engineId: engine,
  voiceId: voice,
  totalWords: words,
  speed: speed,
  language: language,
);

const _models = [
  VoiceModel(
    id: 'kokoro',
    displayName: 'Kokoro',
    state: 'ready',
    speedX: 20,
    languages: ['en', 'es'],
  ),
  VoiceModel(
    id: 'kitten',
    displayName: 'Kitten TTS',
    state: 'ready',
    speedX: 10,
    languages: ['en', 'nl'],
  ),
  VoiceModel(
    id: 'zonos',
    displayName: 'Zonos 3',
    state: 'off',
    speedX: 2,
    languages: ['en', 'nl'],
  ),
  VoiceModel(
    id: 'voxcpm',
    displayName: 'VoxCPM2',
    state: 'unavailable',
    languages: ['en'],
  ),
];

const _engines = [
  EngineInfo(
    id: 'kokoro',
    defaultVoice: 'af_heart',
    voices: [
      EngineVoice(id: 'af_heart', name: 'Heart', language: 'en-US'),
      EngineVoice(id: 'bf_emma', name: 'Emma', language: 'en-GB'),
      EngineVoice(id: 'ef_dora', name: 'Dora', language: 'es'),
    ],
  ),
  EngineInfo(
    id: 'kitten',
    defaultVoice: 'en_iris',
    voices: [
      EngineVoice(
        id: 'en_iris',
        name: 'Iris',
        language: 'en-US',
        description: 'Calm narrator',
      ),
      EngineVoice(id: 'nl_sanne', name: 'Sanne', language: 'nl-NL'),
      EngineVoice(id: 'nl_bram', name: 'Bram', language: 'nl-NL'),
    ],
  ),
  EngineInfo(id: 'zonos'),
];

class _Api extends FakeApi {
  _Api(this.docs);
  final List<DocSummary> docs;
  bool oldDesktop = false;
  List<EngineInfo> engines = _engines;
  final voiceSet = <(String, String, String)>[];
  final queued = <String>[];
  final samples = <String>[];
  double fraction = 0;

  @override
  Future<List<DocSummary>> listDocs() async => docs;
  @override
  Future<List<VoiceModel>> listModels() async {
    if (oldDesktop) throw ApiException(404, 'Not found');
    return _models;
  }

  @override
  Future<List<EngineInfo>> listEngines() async => engines;
  @override
  Future<SynthesisProgress> synthesisProgress(
    String docId, {
    String? engineId,
    String? voiceId,
  }) async => SynthesisProgress(total: 100, ready: (fraction * 100).round());
  @override
  Future<DocSummary> setVoice(String docId, String e, String v) async {
    voiceSet.add((docId, e, v));
    return docs.firstWhere((d) => d.id == docId);
  }

  @override
  Future<bool?> synthesizeAll(String docId) async {
    queued.add(docId);
    return true;
  }

  final first = <String>[];
  @override
  Future<DesktopQueue> enqueue(List<String> docIds, {int? position}) async {
    if (position == 0) first.addAll(docIds);
    return const DesktopQueue();
  }

  @override
  Future<Uint8List?> voiceSample(String engineId, String voiceId) async {
    samples.add('$engineId/$voiceId');
    return Uint8List.fromList([1, 2, 3]);
  }
}

class _Downloads extends DownloadManager {
  _Downloads(Deps base, SharedPreferences prefs)
    : super(prefs: prefs, baseDir: base.downloads.baseDir, app: base.app);
  final started = <String>[];
  @override
  Future<void> startBook(DocSummary doc, {bool prepare = true}) async =>
      started.add(doc.id);
}

void main() {
  group('estimates', () {
    test('audio left from words and what is done', () {
      expect(remainingAudioSeconds(15500), 6000);
      expect(remainingAudioSeconds(15500, fractionDone: .5), 3000);
      expect(remainingAudioSeconds(null), isNull);
      expect(remainingAudioSeconds(0), isNull);
    });

    test('said the way a person would', () {
      expect(formatEstimate(30), 'under a minute');
      expect(formatEstimate(4 * 60), 'about 4 min');
      expect(formatEstimate(23 * 60), 'about 25 min');
      expect(formatEstimate(2.2 * 3600), 'about 2 h');
      expect(formatEstimate(2.3 * 3600), 'about 2.5 h');
      expect(formatEstimate(20 * 3600), 'about 20 h');
      expect(formatEstimate(72 * 3600), 'about 3 days');
      expect(formatEstimate(null), isNull);
    });

    test('languages compare by their first part', () {
      expect(sameLanguage('en', 'en-GB'), isTrue);
      expect(sameLanguage('nb', 'no-NO'), isTrue);
      expect(sameLanguage('nl', 'en'), isFalse);
      expect(sameLanguage(null, null), isFalse);
      expect(languageName('nl-NL'), 'Dutch');
      expect(languageName('xx'), 'xx');
    });

    test('DocSummary reads the book length fields', () {
      final d = DocSummary.fromJson({
        'id': 'a',
        'total_words': 1200,
        'speed': 1.5,
        'language': 'nl',
      });
      expect(d.totalWords, 1200);
      expect(d.speed, 1.5);
      expect(d.language, 'nl');
      expect(DocSummary.fromJson(d.toJson()).totalWords, 1200);
      expect(DocSummary.fromJson({'id': 'b'}).speed, 1);
    });
  });

  test('what a book skips: its settings, or what the narrator left out', () {
    Map<String, dynamic> j(String engine) => {
      'id': 'a',
      'engine_id': engine,
      'skip_tables': true,
      'recording_voice_id': 'rec-1',
    };
    expect(DocSummary.fromJson(j('kokoro')).skips, 'skip_tables');
    final d = DocSummary.fromJson(j('recording'));
    expect(d.skips, 'recording');
    expect(DocSummary.fromJson(d.toJson()).skips, 'recording');
    expect(d.withPhoneListening().recordingVoiceId, 'rec-1');
  });

  group('Prepare on computer', () {
    late FakeBackend sample;
    setUp(() {
      sample = FakeBackend();
      prepareSampleBackend = () => sample;
      // The older cases here only prepare; the download switch has its own.
      prepareDownloadDefault = false;
    });

    Future<(Deps, _Api)> open(WidgetTester t, List<DocSummary> docs) async {
      t.view.physicalSize = const Size(1080, 2400);
      t.view.devicePixelRatio = 2.8125;
      addTearDown(t.view.reset);
      final d = await makeDeps(ConnStatus.connected);
      final api = _Api(docs);
      d.app.api = api;
      await t.pumpWidget(KotobaApp(deps: d));
      await t.pumpAndSettle();
      await showComputer(t);
      return (d, api);
    }

    Future<void> selectAndPrepare(WidgetTester t, List<String> titles) async {
      await t.longPress(find.text(titles.first).last);
      await t.pumpAndSettle();
      for (final title in titles.skip(1)) {
        await t.tap(find.text(title).last);
        await t.pumpAndSettle();
      }
      await t.tap(find.byKey(const Key('prepare-selected')));
      await t.pumpAndSettle();
    }

    String? subtitleOf(WidgetTester t, String modelId) {
      final tile = t.widget<ListTile>(
        find.byKey(Key('prepare-model-$modelId')),
      );
      return (tile.subtitle as Text?)?.data;
    }

    testWidgets('fits a small screen with a large font', (t) async {
      final (_, api) = await open(t, [
        book('a', title: 'A rather long title of a book ' * 4),
      ]);
      api.fraction = 0.4;
      await t.longPress(find.textContaining('A rather long').last);
      await t.pumpAndSettle();
      t.view.physicalSize = const Size(320, 568);
      t.view.devicePixelRatio = 1;
      t.platformDispatcher.textScaleFactorTestValue = 2;
      addTearDown(t.platformDispatcher.clearAllTestValues);
      await t.pumpAndSettle();
      t.takeException(); // the page under it isn't what this is about
      await t.tap(find.byKey(const Key('prepare-selected')));
      await t.pumpAndSettle();
      expect(t.takeException(), isNull);
      final list = find
          .descendant(
            of: find.byType(PrepareSheet),
            matching: find.byType(Scrollable),
          )
          .first;
      Future<Finder> to(String key) async {
        final f = find.byKey(Key(key));
        await t.scrollUntilVisible(f, 60, scrollable: list);
        await t.ensureVisible(f);
        await t.pumpAndSettle();
        return f;
      }

      await t.tap(await to('prepare-voice-bf_emma'));
      await t.pumpAndSettle();
      final go = await to('prepare-confirm');
      expect(t.takeException(), isNull);
      expect(go.hitTestable(), findsOneWidget);
    });

    testWidgets("the book's voice comes first in the list (#295)", (t) async {
      await open(t, [book('a', title: 'Alpha', voice: 'bf_emma')]);
      await selectAndPrepare(t, ['Alpha']);
      expect(
        t.getTopLeft(find.byKey(const Key('prepare-voice-bf_emma'))).dy,
        lessThan(
          t.getTopLeft(find.byKey(const Key('prepare-voice-af_heart'))).dy,
        ),
      );
    });

    testWidgets('the user\'s own voices come next (#331)', (t) async {
      final (_, api) = await open(t, [
        book('a', title: 'Alpha', voice: 'bf_emma'),
      ]);
      // The user's own mix, last in the engine's list.
      api.engines = [
        const EngineInfo(
          id: 'kokoro',
          defaultVoice: 'af_heart',
          voices: [
            EngineVoice(id: 'af_heart', name: 'Heart'),
            EngineVoice(id: 'bf_emma', name: 'Emma', language: 'en-GB'),
            EngineVoice(id: 'af_blend_1', name: 'Heart+', made: 'blend'),
          ],
        ),
      ];
      await selectAndPrepare(t, ['Alpha']);
      double y(String id) =>
          t.getTopLeft(find.byKey(Key('prepare-voice-$id'))).dy;
      expect(y('bf_emma'), lessThan(y('af_blend_1')));
      // Heart, the engine's first voice, only after it.
      expect(find.byKey(const Key('prepare-voice-af_heart')), findsNothing);
      await t.scrollUntilVisible(
        find.byKey(const Key('prepare-voice-af_heart')),
        100,
        scrollable: find.byType(Scrollable).last,
      );
      expect(y('af_blend_1'), lessThan(y('af_heart')));
    });

    testWidgets('lists the ready models with times; switches and queues', (
      t,
    ) async {
      final (_, api) = await open(t, [
        book('a', title: 'Alpha'),
        book('b', title: 'Beta'),
      ]);
      await selectAndPrepare(t, ['Alpha', 'Beta']);

      expect(find.text('Prepare on computer'), findsOneWidget);
      expect(find.text('2 books'), findsOneWidget);
      // 2 x 100 min of audio, in English.
      expect(find.text('English · about 3.5 h of audio'), findsOneWidget);
      // Kokoro at 20x: 200 min / 20; Kitten at 10x: 200 min / 10.
      expect(subtitleOf(t, 'kokoro'), 'Ready in about 10 min');
      expect(subtitleOf(t, 'kitten'), 'Ready in about 20 min');
      // Not on yet: the phone can't turn it on.
      expect(subtitleOf(t, 'zonos'), 'Turn it on in Kotoba on your computer');
      expect(
        t
            .widget<ListTile>(find.byKey(const Key('prepare-model-zonos')))
            .enabled,
        isFalse,
      );
      // This computer can't run it at all: not listed.
      expect(find.byKey(const Key('prepare-model-voxcpm')), findsNothing);
      // The book's model and its voice are both marked.
      expect(
        find.descendant(
          of: find.byKey(const Key('prepare-model-kokoro')),
          matching: find.text('current'),
        ),
        findsOneWidget,
      );
      expect(
        find.descendant(
          of: find.byKey(const Key('prepare-voice-af_heart')),
          matching: find.text('current'),
        ),
        findsOneWidget,
      );
      // English voices only, the book's own picked.
      expect(find.text('Heart'), findsOneWidget);
      expect(find.text('Emma'), findsOneWidget);
      expect(find.text('Dora'), findsNothing);
      expect(
        t
            .widget<ListTile>(find.byKey(const Key('prepare-voice-af_heart')))
            .selected,
        isTrue,
      );

      // Another model: its default voice.
      await t.ensureVisible(find.byKey(const Key('prepare-model-kitten')));
      await t.pumpAndSettle();
      await t.tap(find.byKey(const Key('prepare-model-kitten')));
      await t.pumpAndSettle();
      expect(find.text('Iris'), findsOneWidget);
      expect(find.text('Calm narrator'), findsOneWidget);
      expect(find.text('Sanne'), findsNothing);
      expect(
        t
            .widget<ListTile>(find.byKey(const Key('prepare-voice-en_iris')))
            .selected,
        isTrue,
      );

      await t.tap(find.byKey(const Key('prepare-confirm')));
      await t.pumpAndSettle();
      expect(api.voiceSet, [
        ('a', 'kitten', 'en_iris'),
        ('b', 'kitten', 'en_iris'),
      ]);
      expect(api.queued, ['a', 'b']);
      expect(find.text('Preparing 2 books on your computer'), findsOneWidget);
      expect(find.byKey(const Key('selection-bar')), findsNothing);
    });

    testWidgets('same voice: only queued; done part counts', (t) async {
      final (_, api) = await open(t, [book('a', title: 'Alpha')]);
      api.fraction = .5;
      await selectAndPrepare(t, ['Alpha']);
      expect(
        find.text('English · about 1.5 h of audio, 50% already prepared'),
        findsOneWidget,
      );
      // Kokoro has 50 min left (20x); Kitten starts over (10x).
      expect(subtitleOf(t, 'kokoro'), 'Ready in about 3 min');
      expect(subtitleOf(t, 'kitten'), 'Ready in about 10 min');
      await t.tap(find.byKey(const Key('prepare-confirm')));
      await t.pumpAndSettle();
      expect(api.voiceSet, isEmpty);
      expect(api.queued, ['a']);
      expect(find.text('Preparing 1 book on your computer'), findsOneWidget);
    });

    testWidgets('read by a person: that stays, unless another is chosen', (
      t,
    ) async {
      final (_, api) = await open(t, [
        book('a', title: 'Alpha', engine: 'recording', voice: 'rec-1'),
      ]);
      api.fraction = 1;
      await selectAndPrepare(t, ['Alpha']);
      expect(subtitleOf(t, 'recording'), 'Already prepared');
      expect(find.byKey(const Key('prepare-redo-warning')), findsNothing);
      await t.tap(find.byKey(const Key('prepare-model-kokoro')));
      await t.pumpAndSettle();
      expect(find.textContaining('instead of the human'), findsOneWidget);
      await t.tap(find.byKey(const Key('prepare-model-recording')));
      await t.pumpAndSettle();
      await t.tap(find.byKey(const Key('prepare-confirm')));
      await t.pumpAndSettle();
      expect(api.voiceSet, isEmpty);
      expect(api.queued, ['a']);
    });

    testWidgets('among others, it keeps its narrator', (t) async {
      final (_, api) = await open(t, [
        book('a', title: 'Alpha', engine: 'recording', voice: 'rec-1'),
        book('b', title: 'Beta'),
      ]);
      await selectAndPrepare(t, ['Alpha', 'Beta']);
      expect(find.byKey(const Key('prepare-narrated')), findsOneWidget);
      expect(find.byKey(const Key('prepare-model-recording')), findsNothing);
      await t.tap(find.byKey(const Key('prepare-model-kitten')));
      await t.pumpAndSettle();
      await t.tap(find.byKey(const Key('prepare-confirm')));
      await t.pumpAndSettle();
      expect(api.voiceSet, [('b', 'kitten', 'en_iris')]);
      expect(api.queued, unorderedEquals(['a', 'b']));
    });

    testWidgets('Prepare first puts the books at the front of the queue', (
      t,
    ) async {
      final (_, api) = await open(t, [
        book('a', title: 'Alpha'),
        book('b', title: 'Beta'),
      ]);
      await selectAndPrepare(t, ['Alpha', 'Beta']);
      await t.tap(find.byKey(const Key('prepare-first')));
      await t.pumpAndSettle();
      await t.tap(find.byKey(const Key('prepare-confirm')));
      await t.pumpAndSettle();
      expect(api.first, ['a', 'b']);
      expect(api.queued, isEmpty);
    });

    testWidgets('with Download on, the books come to this phone too', (
      t,
    ) async {
      t.view.physicalSize = const Size(1080, 2400);
      t.view.devicePixelRatio = 2.8125;
      addTearDown(t.view.reset);
      final base = await makeDeps(ConnStatus.connected);
      final api = _Api([book('a', title: 'Alpha'), book('b', title: 'Beta')]);
      base.app.api = api;
      // Records the downloads instead of running them (no network here).
      final downloads = _Downloads(base, await SharedPreferences.getInstance());
      final d = Deps(
        app: base.app,
        downloads: downloads,
        uploads: base.uploads,
        tracker: base.tracker,
        child: const SizedBox(),
      );
      await t.pumpWidget(KotobaApp(deps: d));
      await t.pumpAndSettle();
      await showComputer(t);
      await selectAndPrepare(t, ['Alpha', 'Beta']);
      await t.tap(find.byKey(const Key('prepare-download')));
      await t.pumpAndSettle();
      await t.tap(find.byKey(const Key('prepare-confirm')));
      await t.pumpAndSettle();
      expect(api.queued, ['a', 'b']);
      expect(downloads.started, ['a', 'b']);
      expect(
        find.text('Preparing 2 books; they come to this phone when ready'),
        findsOneWidget,
      );
      // The switch remembers its last position.
      expect(prepareDownloadDefault, isTrue);
    });

    testWidgets('played twice as fast: it takes as long to make', (t) async {
      await open(t, [book('a', title: 'Alpha', speed: 2)]);
      await selectAndPrepare(t, ['Alpha']);
      expect(subtitleOf(t, 'kitten'), 'Ready in about 10 min');
    });

    testWidgets('a Dutch book: models without Dutch are out', (t) async {
      final (_, api) = await open(t, [
        book('a', title: 'Alpha', language: 'nl', engine: 'kokoro'),
      ]);
      await selectAndPrepare(t, ['Alpha']);
      expect(subtitleOf(t, 'kokoro'), "Doesn't speak Dutch");
      // Starts on the first model that can read it.
      expect(find.text('Sanne'), findsOneWidget);
      expect(find.text('Bram'), findsOneWidget);
      expect(find.text('Iris'), findsNothing);
      expect(find.text('2 voices in Dutch'), findsOneWidget);
      expect(
        find.textContaining('will be prepared again'),
        findsNothing, // nothing prepared yet
      );
      await t.ensureVisible(find.byKey(const Key('prepare-voice-nl_bram')));
      await t.pumpAndSettle();
      await t.tap(find.byKey(const Key('prepare-voice-nl_bram')));
      await t.pumpAndSettle();
      await t.tap(find.byKey(const Key('prepare-confirm')));
      await t.pumpAndSettle();
      expect(api.voiceSet, [('a', 'kitten', 'nl_bram')]);
    });

    /// Taps Emma's play button and waits (real time: the sample is written
    /// to a real file) until it plays, not a fixed while: a slow CI machine
    /// took longer than the 200 ms this used to give it.
    Future<void> playSample(WidgetTester t) => t.runAsync(() async {
      await t.ensureVisible(find.byKey(const Key('prepare-play-bf_emma')));
      await t.pumpAndSettle();
      await t.tap(find.byKey(const Key('prepare-play-bf_emma')));
      for (var i = 0; i < 100 && !sample.playing; i++) {
        await Future<void>.delayed(const Duration(milliseconds: 50));
      }
    });

    testWidgets('plays a voice sample from the computer', (t) async {
      final (_, api) = await open(t, [book('a', title: 'Alpha')]);
      await selectAndPrepare(t, ['Alpha']);
      await playSample(t);
      await t.pump();
      expect(api.samples, ['kokoro/bf_emma']);
      expect(sample.playing, isTrue);
      // Playing a voice also picks it.
      expect(
        t
            .widget<ListTile>(find.byKey(const Key('prepare-voice-bf_emma')))
            .selected,
        isTrue,
      );
      expect(find.byTooltip('Stop Emma'), findsOneWidget);
      await t.ensureVisible(find.byKey(const Key('prepare-play-bf_emma')));
      await t.pumpAndSettle();
      await t.tap(find.byKey(const Key('prepare-play-bf_emma')));
      await t.pump();
      expect(sample.playing, isFalse);
      // Played again: no second fetch.
      await playSample(t);
      await t.pump();
      expect(sample.playing, isTrue);
      expect(api.samples, ['kokoro/bf_emma']);
      await t.ensureVisible(find.byKey(const Key('prepare-play-bf_emma')));
      await t.pumpAndSettle();
      await t.tap(find.byKey(const Key('prepare-play-bf_emma')));
      await t.pump();
      // Cancel: nothing changes on the computer, still selecting.
      await t.tap(find.text('Cancel'));
      await t.pumpAndSettle();
      expect(api.voiceSet, isEmpty);
      expect(api.queued, isEmpty);
      expect(find.byKey(const Key('selection-bar')), findsOneWidget);
    });

    testWidgets('an older computer says to update', (t) async {
      final (_, api) = await open(t, [book('a', title: 'Alpha')]);
      api.oldDesktop = true;
      await selectAndPrepare(t, ['Alpha']);
      expect(
        find.text('Update Kotoba on your computer to choose voices here.'),
        findsOneWidget,
      );
      expect(find.byKey(const Key('prepare-confirm')), findsNothing);
    });

    testWidgets('books still importing are left out', (t) async {
      final (_, _) = await open(t, [
        book('a', title: 'Alpha', status: 'extracting'),
      ]);
      await selectAndPrepare(t, ['Alpha']);
      expect(find.text('Prepare on computer'), findsNothing);
      expect(
        find.text('None of these books is ready to prepare yet'),
        findsOneWidget,
      );
    });
  });
}
