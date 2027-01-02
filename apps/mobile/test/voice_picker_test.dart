// The voice list in the player (#99): what plays without the computer, and
// asking for another voice ahead of time.
import 'dart:async';
import 'dart:convert';
import 'dart:io';
import 'dart:typed_data';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:kotoba_companion/app.dart';
import 'package:kotoba_companion/player/voice_sheet.dart'
    show androidVoiceRegion;
import 'package:kotoba_companion/player/audio_backend.dart';
import 'package:kotoba_companion/player/player_controller.dart';
import 'package:kotoba_companion/player/player_host.dart';
import 'package:kotoba_companion/player/player_screen.dart';
import 'package:kotoba_companion/player/player_store.dart';
import 'package:kotoba_companion/protocol/book_text.dart';
import 'package:kotoba_companion/protocol/bundle.dart';
import 'package:kotoba_companion/protocol/models.dart';
import 'package:kotoba_companion/protocol/text_models.dart';
import 'package:kotoba_companion/state/app_state.dart';
import 'package:kotoba_companion/state/phone_voices.dart';
import 'package:kotoba_companion/state/voice_choices.dart';
import 'package:kotoba_companion/storage/chunk_store.dart';
import 'package:kotoba_companion/widgets/phone_voice_tile.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'phone_voice_test.dart' show book, part, textOf;
import 'player_test.dart' show FakeBackend;
import 'support/fake_player.dart';
import 'support/fake_speaker.dart';
import 'widget_test.dart' show FakeApi, makeDeps;

/// Seconds of audio a part takes in each voice.
const lengths = {
  'af_heart': 4.0,
  'af_bella': 6.0,
  'bf_emma': 5.0,
  'rec-1': 7.0,
};

Uint8List audio(String voice, int i) =>
    Uint8List.fromList([0x4f, lengths.keys.toList().indexOf(voice), i]);

/// A computer with one book of four parts.
class _Computer extends FakeApi {
  String voice = 'af_heart';

  /// The audiobook added to the book, if any.
  String? recording;

  /// Parts of the book there are so far.
  int parts = 4;
  final asked = <String>[];
  final samples = <String>[];
  int queued = 0;

  /// Parts prepared in the current voice.
  int ready = 4;
  int? refuse;
  bool down = false;
  bool growing = false;

  /// The book's language as the computer gives it.
  String? language = 'en';

  DocSummary get doc => DocSummary(
    id: 'd1',
    title: 'Book',
    filename: 'b.epub',
    format: 'epub',
    status: 'ready',
    hasCover: false,
    language: language,
    engineId: voice == recording ? 'recording' : 'kokoro',
    voiceId: voice,
    recordingVoiceId: recording,
    textGrowing: growing,
  );
  List<StreamChunk> get chunks => [
    for (var i = 0; i < parts; i++)
      StreamChunk(
        id: 'c$i',
        index: i,
        sentenceIds: part(i).sentenceIds,
        textLength: textOf(i).length,
        chapterId: part(i).chapterId,
      ),
  ];

  @override
  Future<List<DocSummary>> listDocs() async => [doc];
  @override
  Future<DocSummary> getDoc(String id) async => doc;
  @override
  Future<List<StreamChunk>> getChunks(
    String id, {
    void Function(List<TextChunk> chunks)? onText,
  }) async => chunks;
  @override
  Future<List<double?>> getDurations(String d, String e, String v) async => [
    for (var i = 0; i < parts; i++) i < ready ? lengths[v] : null,
  ];
  @override
  Future<Uint8List?> chunkAudio(
    String d,
    String id,
    String e,
    String v, {
    Duration stall = Duration.zero,
  }) async {
    final i = int.parse(id.substring(1));
    return i < ready ? audio(v, i) : null;
  }

  @override
  Future<bool> chunkBundle(
    String d,
    List<String> ids,
    String e,
    String v,
    void Function(BundlePart part) onPart, {
    bool Function()? cancelled,
    Duration stall = Duration.zero,
  }) async => false;
  @override
  Future<List<ChunkWord>?> chunkWords(
    String d,
    String id,
    String e,
    String v,
  ) async => null;
  @override
  Future<List<TextChunk>> getTextChunks(String d) async => [
    for (var i = 0; i < 4; i++) part(i),
  ];
  @override
  Future<BookText> getBookText(String d) async => book;
  @override
  Future<Uint8List?> cover(String d) async => null;
  @override
  Future<SynthesisProgress> synthesisProgress(
    String d, {
    String? engineId,
    String? voiceId,
  }) async => SynthesisProgress(total: 4, ready: ready, pending: 4 - ready);
  @override
  Future<void> prioritizeChunks(
    String d,
    List<String> ids, {
    bool background = false,
  }) async {}
  @override
  Future<bool?> synthesizeAll(String d) async {
    queued++;
    return true;
  }

  /// Where the phone said it is: (sentence, seconds into its part).
  final places = <(String, double)>[];
  @override
  Future<void> putPosition(
    String d,
    String sentence,
    double offset, {
    Duration Function()? age,
    int? atMs,
    CancelToken? cancel,
  }) async => places.add((sentence, offset));
  @override
  Future<void> putNowPlaying(Map<String, Object?> body) async {}
  @override
  Future<void> clearNowPlaying() async {}

  @override
  Future<DocSummary> setVoice(String d, String e, String v) async {
    if (down) throw const SocketException('down');
    if (refuse != null) throw ApiException(refuse!, 'no');
    asked.add('$d $e/$v');
    voice = v;
    return doc;
  }

  @override
  Future<List<VoiceModel>> listModels() async => const [
    VoiceModel(id: 'kokoro', displayName: 'Kokoro', state: 'ready'),
    VoiceModel(id: 'kitten', displayName: 'Kitten', state: 'off'),
  ];
  @override
  Future<List<EngineInfo>> listEngines() async => const [
    EngineInfo(
      id: 'kokoro',
      voices: [
        EngineVoice(id: 'af_heart', name: 'Heart'),
        EngineVoice(id: 'af_bella', name: 'Bella'),
        EngineVoice(id: 'bf_emma', name: 'Emma', language: 'en-GB'),
        EngineVoice(id: 'ef_dora', name: 'Dora', language: 'es'),
        // The user's own mix: the engine lists it after its own voices.
        EngineVoice(id: 'af_blend_1', name: 'Heart+', made: 'blend'),
      ],
    ),
  ];
  @override
  Future<Uint8List?> voiceSample(String e, String v) async {
    samples.add(v);
    return Uint8List.fromList([1, 2, 3]);
  }
}

extension on Deps {
  Widget around(Widget child) => Deps(
    app: app,
    downloads: downloads,
    uploads: uploads,
    tracker: tracker,
    player: player,
    child: child,
  );
}

class _Rig {
  _Rig(this.deps, this.pc, this.players);
  final Deps deps;
  final _Computer pc;
  final List<FakeAudioPlayer> players;
  PlayerHost get host => deps.player!;
  VoiceChoices get choices => host.voiceChoices!;
  PlayerController get c => (host.current ?? host.preview)!;
  ChunkStore get store => deps.downloads.chunkStore;

  void connect() {
    deps.app
      ..api = pc
      ..status = ConnStatus.connected
      ..notifyListeners();
  }

  void disconnect() {
    deps.app
      ..api = null
      ..status = ConnStatus.searching
      ..notifyListeners();
  }

  /// Which voice the parts in the player are in.
  Set<String> get playing => {
    for (final s in players.last.list)
      lengths.keys.elementAt(((s as dynamic).bytes as Uint8List)[1]),
  };

  /// Saves the book in [voice] on the phone, up to [parts].
  Future<void> save(String voice, {int parts = 4}) async {
    await store.writeManifest(
      BookManifest(
        docId: 'd1',
        title: 'Book',
        engineId: 'kokoro',
        voiceId: voice,
        chunks: pc.chunks,
        durations: {for (var i = 0; i < parts; i++) 'c$i': lengths[voice]!},
      ),
    );
    for (var i = 0; i < parts; i++) {
      await store.saveChunk(
        'd1',
        'c$i',
        opus: audio(voice, i),
        durationS: lengths[voice],
      );
    }
    await writeJson(store.textChunksPath('d1'), [
      for (var i = 0; i < 4; i++) part(i).toJson(),
    ]);
    await writeJson(store.bookTextPath('d1'), book.toJson());
  }
}

Future<_Rig> _rig() async {
  final base = await makeDeps(ConnStatus.searching);
  final pc = _Computer();
  final prefs = await SharedPreferences.getInstance();
  final players = <FakeAudioPlayer>[];
  final downloads = base.downloads;
  final choices = VoiceChoices(
    prefs: prefs,
    app: base.app,
    samplesDir: Directory('${downloads.baseDir.path}/samples'),
    onSent: downloads.noteVoice,
    retry: const Duration(milliseconds: 50),
  );
  addTearDown(choices.dispose);
  final host = PlayerHost(
    app: base.app,
    store: PlayerStore(prefs),
    chunkStore: downloads.chunkStore,
    texts: downloads.texts,
    phoneVoices: PhoneVoices(prefs: prefs, speaker: FakeSpeaker()),
    voiceChoices: choices,
    beforeReopen: (id) => downloads.books[id]?.takeNewVoice(),
    streamPlayer: () {
      final p = FakeAudioPlayer((s) {
        final b = (s as dynamic).bytes as Uint8List;
        return wavSeconds(b) ?? lengths.values.elementAt(b[1]);
      });
      players.add(p);
      return p;
    },
  );
  addTearDown(host.close);
  downloads.onNewVoice = (id) =>
      host.store.toSentenceStart(PlayerHost.streamId(id));
  return _Rig(
    Deps(
      app: base.app,
      downloads: downloads,
      uploads: base.uploads,
      tracker: base.tracker,
      player: host,
      child: const SizedBox(),
    ),
    pc,
    players,
  );
}

/// Lets real file access and the screen take turns until [ok].
Future<void> _until(WidgetTester t, String what, bool Function() ok) async {
  for (var i = 0; i < 300; i++) {
    if (ok()) return;
    await t.runAsync(
      () => Future<void>.delayed(const Duration(milliseconds: 10)),
    );
    await t.pump(const Duration(milliseconds: 50));
  }
  fail('never: $what');
}

/// Lets the sheet close and the player catch up. Not pumpAndSettle: while a
/// new voice gets going the play button shows a spinner, and its loading
/// runs in real time, which pumpAndSettle never lets pass.
Future<void> _settle(WidgetTester t) async {
  for (var i = 0; i < 20; i++) {
    await t.runAsync(
      () => Future<void>.delayed(const Duration(milliseconds: 10)),
    );
    await t.pump(const Duration(milliseconds: 50));
  }
}

Future<void> _open(WidgetTester t, _Rig r) async {
  t.view.physicalSize = const Size(1080, 2400);
  t.view.devicePixelRatio = 2.8125;
  addTearDown(t.view.reset);
  await t.runAsync(() => r.host.openStream(r.pc.doc));
  await t.pumpWidget(
    r.deps.around(MaterialApp(home: PlayerScreen(controller: r.c))),
  );
  await _until(t, 'text', () => r.c.readAlong?.index != null);
}

Future<void> _sheet(WidgetTester t) async {
  await t.tap(find.byKey(const Key('voice')));
  await t.pump();
  // What is saved is read from the disk.
  for (var i = 0; i < 20; i++) {
    await t.runAsync(
      () => Future<void>.delayed(const Duration(milliseconds: 5)),
    );
    await t.pump(const Duration(milliseconds: 20));
  }
}

Future<void> _computerVoices(WidgetTester t) async {
  await t.tap(find.byKey(const Key('voice-computer')));
  await t.pumpAndSettle();
}

void main() {
  test('phone voices are named by their region (#292)', () {
    expect(androidVoiceRegion('English (United Kingdom)'), 'United Kingdom');
    expect(androidVoiceRegion('Nederlands'), 'Nederlands');
  });

  group('requests', () {
    test('wait for the computer, also across a restart', () async {
      final r = await _rig();
      final told = await r.choices.request(
        const VoiceRequest(
          docId: 'd1',
          engineId: 'kokoro',
          voiceId: 'af_bella',
          name: 'Bella',
        ),
      );
      expect(told, isFalse);
      // The app starts again.
      final again = VoiceChoices(
        prefs: await SharedPreferences.getInstance(),
        app: r.deps.app,
        samplesDir: Directory('${r.deps.downloads.baseDir.path}/samples'),
      );
      addTearDown(again.dispose);
      expect(again.requestFor('d1')!.name, 'Bella');
      r.connect();
      await Future<void>.delayed(const Duration(milliseconds: 20));
      expect(r.pc.asked, contains('d1 kokoro/af_bella'));
      expect(r.pc.queued, greaterThan(0));
      expect(again.requestFor('d1'), isNull);
    });

    test('can be cancelled before they are sent', () async {
      final r = await _rig();
      await r.choices.request(
        const VoiceRequest(
          docId: 'd1',
          engineId: 'kokoro',
          voiceId: 'af_bella',
          name: 'Bella',
        ),
      );
      await r.choices.cancel('d1');
      r.connect();
      await Future<void>.delayed(const Duration(milliseconds: 20));
      expect(r.pc.asked, isEmpty);
    });

    test('a hiccup is tried again, a refusal is not', () async {
      final r = await _rig()
        ..connect();
      const bella = VoiceRequest(
        docId: 'd1',
        engineId: 'kokoro',
        voiceId: 'af_bella',
        name: 'Bella',
      );
      r.pc.refuse = 503;
      expect(await r.choices.request(bella), isFalse);
      expect(r.choices.requestFor('d1'), isNotNull);
      r.pc.refuse = null;
      await Future<void>.delayed(const Duration(milliseconds: 120));
      expect(r.pc.asked, ['d1 kokoro/af_bella']);

      r.pc.refuse = 404;
      expect(await r.choices.request(bella), isFalse);
      expect(r.choices.requestFor('d1'), isNull);
      expect(r.choices.refusedFor('d1'), 'Bella');
    });
  });

  test('samples and voices are kept for offline', () async {
    final r = await _rig()
      ..connect();
    await r.choices.refresh();
    expect(r.choices.canSample('kokoro/af_bella'), isTrue);
    await r.choices.sample('kokoro/af_bella');
    r.disconnect();
    expect(r.choices.canSample('kokoro/af_bella'), isTrue);
    expect(r.choices.canSample('kokoro/bf_emma'), isFalse);
    expect(await (await r.choices.sample('kokoro/af_bella')).length(), 3);
    expect(r.pc.samples, ['af_bella']);

    final again = VoiceChoices(
      prefs: await SharedPreferences.getInstance(),
      app: r.deps.app,
      samplesDir: Directory('${r.deps.downloads.baseDir.path}/samples'),
    );
    addTearDown(again.dispose);
    expect(again.canSample('kokoro/af_bella'), isTrue);
    expect(
      [for (final v in again.voicesFor('en')) again.nameOf(v.key)],
      ['Heart', 'Bella', 'Emma', 'Heart+'],
    );
    // Still known as the user's own (#331).
    expect(
      [
        for (final v in again.voicesFor('en'))
          if (v.voice.isOwn) v.voice.id,
      ],
      ['af_blend_1'],
    );
    // Not seen yet: made from the id.
    expect(again.nameOf('kokoro/am_adam'), 'Adam');
  });

  testWidgets('flight mode: everything ready plays, the rest can be asked '
      'for, and the saved audio stays', (t) async {
    final sound = FakeBackend();
    phoneVoiceSampleBackend = () => sound;
    addTearDown(() => phoneVoiceSampleBackend = JustAudioBackend.new);
    final r = await t.runAsync(_rig) as _Rig;
    await t.runAsync(() async {
      await r.save('af_heart');
      r.connect();
      await r.choices.refresh();
      await r.choices.sample('kokoro/af_bella');
      r.disconnect();
    });
    await _open(t, r);
    expect(find.text('Heart'), findsOneWidget);
    await t.runAsync(r.c.play);
    await _until(t, 'sound', () => r.players.last.list.isNotEmpty);
    expect(r.playing, {'af_heart'});

    await _sheet(t);
    expect(find.text('Whole book'), findsOneWidget);
    expect(find.byKey(const Key('phone-voice-en-a')), findsOneWidget);
    // A clip that can't play now has no button.
    expect(
      find.byKey(const Key('voice-saved-kokoro/af_heart-play')),
      findsNothing,
    );
    expect(find.text('Bella'), findsNothing); // folded away
    await _computerVoices(t);
    expect(find.text('Dora'), findsNothing); // Spanish
    expect(find.byKey(const Key('voice-kokoro/bf_emma-play')), findsNothing);
    await t.tap(find.byKey(const Key('voice-kokoro/af_bella-play')));
    await _until(t, 'sample', () => sound.playing);

    // Ask for Bella, cancel, ask again.
    await t.tap(find.byKey(const Key('voice-kokoro/af_bella')));
    await t.pumpAndSettle();
    expect(
      find.text('Will be prepared when your computer is in reach'),
      findsOneWidget,
    );
    await t.tap(find.byKey(const Key('voice-request-cancel')));
    await t.pumpAndSettle();
    expect(find.byKey(const Key('voice-request')), findsNothing);
    await t.tap(find.byKey(const Key('voice-kokoro/af_bella')));
    await t.pumpAndSettle();
    expect(r.choices.requestFor('d1')!.name, 'Bella');
    expect((await t.runAsync(() => r.store.savedIds('d1')))!.length, 4);
    expect(r.playing, {'af_heart'});

    // One of Android's voices starts at once.
    await t.tap(find.byKey(const Key('phone-voice-en-b')));
    await _until(t, 'phone voice', () => r.c.phoneVoice.inUse);
    await _settle(t);
    expect(find.text('Phone voice'), findsOneWidget);
    expect(r.host.phoneVoices!.choiceFor('d1'), isTrue);

    // And back to the saved one.
    await _sheet(t);
    await t.tap(find.byKey(const Key('voice-saved-kokoro/af_heart')));
    await _until(t, 'saved voice', () => !r.c.phoneVoice.inUse);
    await _settle(t);
    expect(find.text('Heart'), findsOneWidget);
    expect(r.choices.requestFor('d1'), isNull); // changed their mind
    await t.runAsync(r.host.close);
  });

  testWidgets('a new voice comes beside the old one, and goes on at the '
      'same sentence', (t) async {
    final r = await t.runAsync(_rig) as _Rig;
    await t.runAsync(() async {
      await r.save('af_heart');
      r.connect();
      await r.choices.refresh();
      await r.deps.downloads.startBook(r.pc.doc);
    });
    await _until(t, 'restored', () => r.deps.downloads.books['d1']!.isComplete);
    await _open(t, r);
    await t.runAsync(r.c.play);
    await _until(t, 'sound', () => r.players.last.list.isNotEmpty);
    // The second sentence of part 1 (20 of its 60 characters in).
    await t.runAsync(() => r.c.seekTo(4000 + 1700));
    r.c.setSleepAfter(const Duration(minutes: 30));

    r.pc.ready = 2; // the computer needs a while
    await _sheet(t);
    await _computerVoices(t);
    await t.tap(find.byKey(const Key('voice-kokoro/af_bella')));
    await _until(t, 'asked', () => r.pc.asked.isNotEmpty);
    await _until(
      t,
      'halfway',
      () => find.textContaining('50% on this phone').evaluate().isNotEmpty,
    );
    expect(r.c.playing, isTrue);
    expect(r.playing, {'af_heart'});

    r.pc.ready = 4;
    r.deps.downloads.books['d1']!.connectionChanged();
    await _until(
      t,
      'new voice',
      () => r.deps.downloads.books['d1']!.newVoiceReady,
    );
    await t.pumpAndSettle();
    expect(r.playing, {'af_heart'}); // never by itself
    final old = r.c;
    Navigator.of(t.element(find.text('Ready on this phone'))).pop();
    await t.pumpAndSettle();
    expect(find.text('Bella is ready on this phone.'), findsOneWidget);
    await t.tap(find.text('Switch'));
    await _until(
      t,
      'switched',
      () =>
          r.host.current != null &&
          r.c != old &&
          r.c.playing &&
          r.players.last.list.isNotEmpty,
    );
    await t.pumpAndSettle();
    expect(r.playing, {'af_bella'});
    expect(find.text('Bella'), findsOneWidget);
    expect(find.byKey(const Key('new-voice-ready')), findsNothing);
    // Part 1 starts at 6 s now; its second sentence is a third in.
    expect(r.c.positionMs, closeTo(8000, 250));
    expect(r.c.sleep.active, isTrue);
    expect(r.store.hasReplacement('d1'), isFalse);
    await t.runAsync(r.host.close);
  });

  testWidgets('nothing saved: the computer\'s new voice plays right away', (
    t,
  ) async {
    final r = await t.runAsync(_rig) as _Rig;
    r.connect();
    await t.runAsync(r.choices.refresh);
    await _open(t, r);
    await t.runAsync(r.c.play);
    await _until(t, 'sound', () => r.players.last.list.isNotEmpty);
    await t.runAsync(() => r.c.seekTo(4000 + 1700));
    final old = r.c;
    await _sheet(t);
    await _computerVoices(t);
    await t.ensureVisible(find.byKey(const Key('voice-kokoro/bf_emma')));
    await t.tap(find.byKey(const Key('voice-kokoro/bf_emma')));
    await _until(
      t,
      'switched',
      () =>
          r.host.current != null &&
          r.c != old &&
          r.players.last.list.isNotEmpty,
    );
    await t.pumpAndSettle();
    expect(r.playing, {'bf_emma'});
    expect(r.pc.places.last, ('b1:s1', 0.0)); // seconds differ per voice
    expect(r.c.positionMs, closeTo(5000 + 5000 / 3, 250));
    expect(find.text('Emma'), findsOneWidget);
    await t.runAsync(r.host.close);
  });

  testWidgets('streamed, not saved: the voice playing is shown on top (#292)', (
    t,
  ) async {
    final r = await t.runAsync(_rig) as _Rig;
    r.connect();
    await t.runAsync(r.choices.refresh);
    await _open(t, r);
    await t.runAsync(r.c.play);
    await _until(t, 'sound', () => r.players.last.list.isNotEmpty);
    await _sheet(t);
    expect(find.text('Playing now'), findsOneWidget);
    expect(find.text('From your computer'), findsOneWidget);
    // Folded away below too, but this one is in sight.
    expect(
      find.byKey(const Key('voice-saved-kokoro/af_heart')),
      findsOneWidget,
    );
    await t.runAsync(r.host.close);
  });

  testWidgets('a book the player knows no language of: the computer says it, '
      'and the user\'s own voices come first (#331)', (t) async {
    final r = await t.runAsync(_rig) as _Rig;
    r.connect();
    await t.runAsync(r.choices.refresh);
    r.pc.language = null;
    await _open(t, r);
    expect(r.c.knownDoc?.language, isNull);
    r.pc.language = 'en';
    await _sheet(t);
    await _computerVoices(t);
    // Only the English voices, the Spanish one left out.
    expect(find.byKey(const Key('voice-kokoro/ef_dora')), findsNothing);
    double y(String k) => t.getTopLeft(find.byKey(Key(k))).dy;
    expect(y('voice-kokoro/af_blend_1'), lessThan(y('voice-kokoro/af_bella')));
    expect(find.textContaining('Your voice'), findsOneWidget);
    await t.runAsync(r.host.close);
  });

  testWidgets('a book read by a person: named so, without a sample, and '
      'there to go back to', (t) async {
    final r = await t.runAsync(_rig) as _Rig;
    r.pc
      ..recording = 'rec-1'
      ..voice = 'rec-1';
    r.connect();
    await t.runAsync(r.choices.refresh);
    await _open(t, r);
    await t.runAsync(r.c.play);
    await _until(t, 'sound', () => r.players.last.list.isNotEmpty);
    expect(find.text('Human narrator'), findsOneWidget); // the voice button
    await _sheet(t);
    const now = Key('voice-saved-recording/rec-1');
    expect(find.byKey(now), findsOneWidget);
    expect(
      find.byKey(const Key('voice-saved-recording/rec-1-play')),
      findsNothing,
    );
    await _computerVoices(t);
    var old = r.c;
    await t.ensureVisible(find.byKey(const Key('voice-kokoro/bf_emma')));
    await t.pumpAndSettle();
    await t.tap(find.byKey(const Key('voice-kokoro/bf_emma')));
    bool switched() =>
        r.host.current != null && r.c != old && r.players.last.list.isNotEmpty;
    await _until(t, 'switched', switched);
    await t.pumpAndSettle();

    await _sheet(t);
    await _computerVoices(t);
    const back = Key('voice-recording/rec-1');
    expect(find.text('The audiobook added to this book'), findsOneWidget);
    double y(Key k) => t.getTopLeft(find.byKey(k)).dy;
    expect(y(back), lessThan(y(const Key('voice-kokoro/af_blend_1'))));
    old = r.c;
    await t.ensureVisible(find.byKey(back));
    await t.pumpAndSettle();
    await t.tap(find.byKey(back));
    await _until(t, 'back', switched);
    expect(r.pc.asked, ['d1 kokoro/bf_emma', 'd1 recording/rec-1']);
    expect(r.playing, {'rec-1'});

    // Taken off the book on the computer: not offered any more.
    await t.pumpAndSettle();
    r.pc
      ..recording = null
      ..voice = 'af_heart';
    await _sheet(t);
    await _computerVoices(t);
    expect(find.byKey(back), findsNothing);
    await t.runAsync(r.host.close);
  });

  testWidgets('a book that got longer since it was opened says so', (t) async {
    final r = await t.runAsync(_rig) as _Rig;
    r.pc
      ..parts = 2
      ..growing = true;
    r.connect();
    await _open(t, r);
    unawaited(r.c.play()); // its timer on the test's clock
    await _until(t, 'sound', () => r.players.last.list.isNotEmpty);
    expect(find.byKey(const Key('more-text')), findsNothing);
    final short = r.c.map!.timeline.durationMs;
    r.pc
      ..parts = 4
      ..growing = false; // that was the last of it
    await t.pump(const Duration(seconds: 31)); // the next look at the lengths
    await _until(
      t,
      'notice',
      () => find.byKey(const Key('more-text')).evaluate().isNotEmpty,
    );
    final old = r.c;
    await t.tap(find.text('Load'));
    await _until(t, 'opened', () => r.host.current != null && r.c != old);
    await _until(
      t,
      'longer',
      () => (r.c.map?.timeline.durationMs ?? 0) > short,
    );
    await _settle(t);
    expect(find.byKey(const Key('more-text')), findsNothing);
    await t.runAsync(r.host.close);
  });

  testWidgets('voices of several languages say which they speak (#331)', (
    t,
  ) async {
    final r = await t.runAsync(_rig) as _Rig;
    r.connect();
    await t.runAsync(r.choices.refresh);
    r.pc.language = null;
    await _open(t, r);
    r.disconnect(); // the computer can't be asked
    await _sheet(t);
    await _computerVoices(t);
    expect(find.byKey(const Key('voice-kokoro/ef_dora')), findsOneWidget);
    expect(find.text('Spanish'), findsOneWidget);
    expect(find.text('English · Your voice'), findsOneWidget);
    await t.runAsync(r.host.close);
  });

  testWidgets('favourites come first, and stay', (t) async {
    final r = await t.runAsync(_rig) as _Rig;
    await t.runAsync(() async {
      await r.save('af_heart', parts: 2);
      r.connect();
      await r.choices.refresh();
      r.disconnect();
    });
    await _open(t, r);
    await _sheet(t);
    expect(find.text('Less than a minute'), findsOneWidget);
    await _computerVoices(t);
    double y(String k) => t.getTopLeft(find.byKey(Key(k))).dy;
    expect(y('voice-kokoro/bf_emma'), greaterThan(y('voice-kokoro/af_bella')));
    await t.tap(find.byKey(const Key('voice-kokoro/bf_emma-star')));
    await t.pumpAndSettle();
    expect(y('voice-kokoro/bf_emma'), lessThan(y('voice-kokoro/af_bella')));
    await t.tap(find.byKey(const Key('phone-voice-en-b-star')));
    await t.pumpAndSettle();
    expect(y('phone-voice-en-b'), lessThan(y('phone-voice-en-a')));
    final prefs = await SharedPreferences.getInstance();
    expect(prefs.getStringList('voice_choices.favourites'), [
      'kokoro/bf_emma',
      'android/en-b',
    ]);
    await t.runAsync(r.host.close);
  });
}

Future<void> writeJson(String path, Object j) =>
    File(path).writeAsString(jsonEncode(j));
