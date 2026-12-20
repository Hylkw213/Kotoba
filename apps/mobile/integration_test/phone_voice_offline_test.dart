// The phone voice end to end on Android: the real app, engine and player,
// with a book of which only the text is on the phone and no computer.
//
//   flutter test integration_test/phone_voice_offline_test.dart \
//     -d <emulator> --dart-define=KOTOBA_THROWAWAY=1 \
//     [--dart-define=KOTOBA_MINUTES=30]
//
// It replaces the app's pairing and library, so use an emulator. With
// KOTOBA_MINUTES it goes on reading that long and checks nothing stalls
// (turn the screen off meanwhile: `adb shell input keyevent 223`).
import 'dart:convert';
import 'dart:io';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:integration_test/integration_test.dart';
import 'package:kotoba_companion/app.dart';
import 'package:kotoba_companion/logic/library_cache.dart';
import 'package:kotoba_companion/main.dart' as app;
import 'package:kotoba_companion/protocol/book_text.dart';
import 'package:kotoba_companion/protocol/models.dart';
import 'package:kotoba_companion/protocol/text_models.dart';
import 'package:kotoba_companion/storage/stores.dart';
import 'package:kotoba_companion/widgets/phone_voice_tile.dart';
import 'package:path_provider/path_provider.dart';
import 'package:shared_preferences/shared_preferences.dart';

const docId = 'doc-phone-voice';
const parts = 400;

void say(String s) => debugPrint('PHONE-VOICE $s');

Future<void> seed() async {
  final base = (await getExternalStorageDirectory())!;
  final prefs = await SharedPreferences.getInstance();
  await DesktopStore(prefs).save(
    const DesktopRecord(id: 'e2e-desktop', name: 'Test Computer', fp: 'ab'),
  );
  const doc = DocSummary(
    id: docId,
    title: 'Text Only',
    filename: 't.epub',
    format: 'epub',
    status: 'ready',
    hasCover: false,
    language: 'en',
    textVersion: 1,
  );
  await DesktopStore(
    prefs,
  ).saveCachedLibrary(encodeLibraryCache([doc], const []));
  final chunks = <TextChunk>[];
  final sentences = <String, SentenceRange>{};
  var at = 0;
  for (var i = 0; i < parts; i++) {
    final lines = [
      'This is part ${i + 1} of the book, and it starts with a short sentence.',
      'The road went on past the mill, where nobody had worked for years, and '
          'down to the river.',
      'She counted ${i + 20} steps before she looked back.',
      'There was a light in the window of the last house, and then there was '
          'none.',
    ];
    final text = lines.join(' ');
    final ids = <String>[];
    var s = at;
    for (var k = 0; k < lines.length; k++) {
      ids.add('b$i:s$k');
      sentences['b$i:s$k'] = SentenceRange(s, s + lines[k].length);
      s += lines[k].length + 1;
    }
    chunks.add(
      TextChunk(
        id: 'chunk-$i',
        index: i,
        text: text,
        sentenceIds: ids,
        chapterId: 'ch-${i ~/ 20}',
        charStart: at,
        charEnd: at + text.length,
        skipped: i == 0, // front matter
      ),
    );
    at += text.length + 1;
  }
  final dir = Directory('${base.path}/texts/$docId')
    ..createSync(recursive: true);
  File(
    '${base.path}/texts/index.json',
  ).writeAsStringSync(jsonEncode([doc.toJson()]));
  File(
    '${dir.path}/chunks.json',
  ).writeAsStringSync(jsonEncode([for (final c in chunks) c.toJson()]));
  File('${dir.path}/text.json').writeAsStringSync(
    jsonEncode(
      BookText(
        chapters: [
          for (var c = 0; c < parts ~/ 20; c++)
            BookChapter(id: 'ch-$c', title: 'Chapter ${c + 1}'),
        ],
        sentences: sentences,
        version: 1,
      ).toJson(),
    ),
  );
}

void main() {
  IntegrationTestWidgetsFlutterBinding.ensureInitialized();
  const minutes = int.fromEnvironment('KOTOBA_MINUTES');

  testWidgets('reads a book that only has its text here', (t) async {
    if (const String.fromEnvironment('KOTOBA_THROWAWAY') != '1') {
      fail('This replaces the app\'s data: see the top of this file.');
    }
    await seed();
    final creds = MemoryCredentialStore()
      ..value = const Credentials('device', 'secret');
    await app.runKotoba(credentialStore: creds);

    Future<void> until(String what, bool Function() ok) async {
      final w = Stopwatch()..start();
      while (!ok()) {
        if (w.elapsed > const Duration(seconds: 30)) fail('never: $what');
        await t.pump(const Duration(milliseconds: 20));
      }
    }

    Finder key(String k) => find.byKey(Key(k));
    await until('library', () => find.text('Text Only').evaluate().isNotEmpty);
    final host = Deps.of(t.element(find.text('Text Only').first)).player!;

    final sw = Stopwatch()..start();
    await t.tap(find.text('Text Only').last);
    await until('player', () => key('play-pause').evaluate().isNotEmpty);
    final opened = sw.elapsedMilliseconds;
    await until('controller', () => (host.preview ?? host.current) != null);
    final c = (host.preview ?? host.current)!;
    final tapAt = sw.elapsedMilliseconds;
    await c.play();
    await until('sound', () => c.playing && c.positionMs > 100);
    say(
      'screen after $opened ms, play tapped at $tapAt ms, '
      'sound at ${sw.elapsedMilliseconds} ms',
    );
    expect(c.phoneVoice.inUse, isTrue);
    await until('label', () => find.text('Phone voice').evaluate().isNotEmpty);
    // The skipped part is not read.
    expect(c.map!.segments.first.chunkId, 'chunk-1');
    await until(
      'words',
      () => c.readAlong!.wordsFor('chunk-1')?.isNotEmpty ?? false,
    );
    expect(c.readAlong!.wordsFor('chunk-1')!.any((w) => w.sentence), isFalse);

    // Sentence by sentence, speed, chapters, seeking back.
    await c.setSpeed(2);
    final from = c.positionMs;
    await Future<void>.delayed(const Duration(seconds: 3));
    await t.pump();
    expect(c.positionMs - from, greaterThan(4000));
    await c.setSpeed(1);
    final seek = Stopwatch()..start();
    await c.nextChapter();
    final chapterAt = c.positionMs;
    await until('next chapter', () => c.positionMs > chapterAt + 100);
    say('sound ${seek.elapsedMilliseconds} ms after a chapter jump');
    expect(c.chapterTitle, 'Chapter 2');
    await c.rewind();
    await c.pause();
    await t.pump(const Duration(seconds: 1));
    final paused = c.positionMs;
    await Future<void>.delayed(const Duration(seconds: 1));
    expect(c.positionMs, paused);
    await c.play();

    // Another of Android's voices, from the player's list.
    await t.tap(key('voice'));
    await until(
      'voice list',
      () => find.text('Ready on this phone').evaluate().isNotEmpty,
    );
    await t.pump(const Duration(seconds: 1));
    say('SHEET');
    await Future<void>.delayed(const Duration(seconds: 2));
    final other = find.byWidgetPredicate(
      (w) => w is PhoneVoiceTile && !w.selected,
    );
    final part = c.map!.locate(c.positionMs)!.segment.chunkId;
    final oldMap = c.map;
    await t.tap(other.first);
    await until('list closed', () => key('voice-computer').evaluate().isEmpty);
    // The new voice has other lengths, so every position is another one.
    await until('new timeline', () => !identical(c.map, oldMap));
    await t.pump(const Duration(seconds: 1));
    final at = c.positionMs;
    await until('other voice', () => c.playing && c.positionMs > at + 300);
    expect(c.map!.locate(c.positionMs)!.segment.chunkId, part);
    expect(c.phoneVoice.inUse, isTrue);

    if (minutes > 0) {
      say('LONG');
      var last = c.positionMs;
      var worst = 99999;
      for (var m = 0; m < minutes * 2; m++) {
        await Future<void>.delayed(const Duration(seconds: 30));
        final now = c.positionMs;
        worst = now - last < worst ? now - last : worst;
        if (m % 10 == 9) {
          say(
            '${(m + 1) ~/ 2} min: ${c.map!.locate(now)!.segment.chunkId}, '
            'playing ${c.playing}, slowest 30 s gave $worst ms, '
            'memory ${ProcessInfo.currentRss >> 20} MB',
          );
        }
        last = now;
      }
      expect(c.playing, isTrue);
      expect(worst, greaterThan(27000));
    }
    await host.close();
    final tmp = Directory(
      '${(await getTemporaryDirectory()).path}/phone_voice',
    );
    expect(tmp.listSync(), isEmpty);
  }, timeout: const Timeout(Duration(minutes: minutes + 5)));
}
