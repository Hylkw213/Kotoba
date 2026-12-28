// The phone app as an offline player: the real app (runKotoba) on the Linux
// desktop build, paired with a computer that is never in reach, with two
// books saved on the phone (one complete, one with a gap near its start).
//
// Run it with `just mobile-offline-e2e` (scripts/mobile-offline-e2e.sh): it
// gives the app an empty, throwaway data folder (XDG_DATA_HOME) and needs
// ffmpeg, which makes the audio. Not part of `flutter test` (test/ only).
import 'dart:convert';
import 'dart:io';
import 'dart:typed_data';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:integration_test/integration_test.dart';
import 'package:kotoba_companion/logic/library_cache.dart';
import 'package:kotoba_companion/main.dart' as app;
import 'package:kotoba_companion/player/logic/stream_plan.dart';
import 'package:kotoba_companion/protocol/book_text.dart';
import 'package:kotoba_companion/protocol/models.dart';
import 'package:kotoba_companion/protocol/text_models.dart';
import 'package:kotoba_companion/storage/chunk_store.dart';
import 'package:kotoba_companion/storage/stores.dart';
import 'package:path_provider/path_provider.dart';
import 'package:shared_preferences/shared_preferences.dart';

const full = 'doc-e2e-full';
const gap = 'doc-e2e-gap';
const chunkS = 3.0; // every saved part is a 3 s tone

/// Seconds shown by a "m:ss" / "h:mm:ss" label.
int seconds(String label) =>
    label.split(':').fold(0, (a, p) => a * 60 + int.parse(p));

Future<Uint8List> tone() async {
  final dir = Directory.systemTemp.createTempSync('kotoba-e2e-audio');
  final out = '${dir.path}/tone.opus';
  final r = await Process.run('ffmpeg', [
    '-hide_banner', '-loglevel', 'error', '-f', 'lavfi', //
    '-i', 'sine=frequency=440:duration=$chunkS', //
    '-c:a', 'libopus', '-b:a', '24k', out,
  ]);
  if (r.exitCode != 0) throw StateError('ffmpeg failed: ${r.stderr}');
  final bytes = File(out).readAsBytesSync();
  dir.deleteSync(recursive: true);
  return bytes;
}

/// One saved book: 3 chapters of 4 parts; [missing] parts are not saved.
Future<void> saveBook(
  ChunkStore store,
  Uint8List opus,
  String docId,
  String title, {
  Set<int> missing = const {},
}) async {
  final chunks = <StreamChunk>[];
  final texts = <TextChunk>[];
  final sentences = <String, SentenceRange>{};
  var at = 0;
  for (var i = 0; i < 12; i++) {
    final ch = 'ch-${i ~/ 4}';
    // Missing parts are long (about 20 s by the timeline's estimate), so a
    // skip over them shows plainly in the position.
    final text = missing.contains(i)
        ? 'Part $i is not on this phone. ${'More words here. ' * 18}'
        : 'Part $i of $title, sentence ${i % 4 + 1} of ${chapterName(ch)}.';
    chunks.add(
      StreamChunk(
        id: 'chunk-$i',
        index: i,
        sentenceIds: ['s$i'],
        textLength: text.length,
        chapterId: ch,
      ),
    );
    texts.add(
      TextChunk(
        id: 'chunk-$i',
        index: i,
        text: text,
        sentenceIds: ['s$i'],
        chapterId: ch,
        charStart: at,
        charEnd: at + text.length,
      ),
    );
    sentences['s$i'] = SentenceRange(at, at + text.length);
    at += text.length + 1;
  }
  await store.writeManifest(
    BookManifest(
      docId: docId,
      title: title,
      engineId: 'kokoro',
      voiceId: 'af_heart',
      chunks: chunks,
      durations: {
        for (var i = 0; i < 12; i++)
          if (!missing.contains(i)) 'chunk-$i': chunkS,
      },
    ),
  );
  for (var i = 0; i < 12; i++) {
    if (missing.contains(i)) continue;
    await store.saveChunk(docId, 'chunk-$i', opus: opus, durationS: chunkS);
  }
  File(
    store.textChunksPath(docId),
  ).writeAsStringSync(jsonEncode([for (final t in texts) t.toJson()]));
  File(store.bookTextPath(docId)).writeAsStringSync(
    jsonEncode(
      BookText(
        chapters: [
          for (var c = 0; c < 3; c++)
            BookChapter(id: 'ch-$c', title: chapterName('ch-$c'), level: 1),
        ],
        sentences: sentences,
        images: const [],
      ).toJson(),
    ),
  );
}

String chapterName(String id) =>
    const {'ch-0': 'Opening', 'ch-1': 'Middle', 'ch-2': 'Ending'}[id]!;

/// The phone's state before the app starts: paired, two books saved.
Future<void> seed() async {
  final base = await getApplicationSupportDirectory();
  final xdg = Platform.environment['XDG_DATA_HOME'] ?? '';
  if (!xdg.contains('kotoba-offline-e2e') || !base.path.startsWith(xdg)) {
    throw StateError(
      'Run this with `just mobile-offline-e2e`: it needs a throwaway data '
      'folder, not ${base.path}.',
    );
  }
  final store = ChunkStore(base);
  final opus = await tone();
  await saveBook(store, opus, full, 'Full Book');
  await saveBook(store, opus, gap, 'Gap Book', missing: {1, 2});
  final prefs = await SharedPreferences.getInstance();
  await DesktopStore(prefs).save(
    const DesktopRecord(id: 'e2e-desktop', name: 'Test Computer', fp: 'ab'),
  );
  // The library as the phone last saw it: one more book, not downloaded.
  DocSummary doc(String id, String title) => DocSummary(
    id: id,
    title: title,
    filename: '$id.epub',
    format: 'epub',
    status: 'ready',
    hasCover: false,
  );
  await DesktopStore(prefs).saveCachedLibrary(
    encodeLibraryCache([
      doc(full, 'Full Book'),
      doc(gap, 'Gap Book'),
      doc('doc-e2e-elsewhere', 'Not On The Phone'),
    ], const []),
  );
  await prefs.setString(
    'chunk_books',
    jsonEncode([
      {'doc_id': full, 'title': 'Full Book', 'paused': false},
      {'doc_id': gap, 'title': 'Gap Book', 'paused': false},
    ]),
  );
}

void main() {
  IntegrationTestWidgetsFlutterBinding.ensureInitialized();

  testWidgets('works as an offline player', (t) async {
    // Any Flutter error (e.g. setState mid-frame) fails the test by itself.
    Future<void> wait([int ms = 600]) async {
      final end = DateTime.now().add(Duration(milliseconds: ms));
      while (DateTime.now().isBefore(end)) {
        await t.pump(const Duration(milliseconds: 50));
        await Future<void>.delayed(const Duration(milliseconds: 20));
      }
    }

    Future<void> tap(Finder f, [int ms = 600]) async {
      expect(f, findsWidgets);
      await t.tap(f.first, warnIfMissed: false);
      await wait(ms);
    }

    Finder key(String k) => find.byKey(Key(k));
    String label(String k) {
      final w = t.widget(key(k));
      return w is Text ? w.data ?? '' : '';
    }

    int elapsed() => seconds(label('elapsed'));
    String chapter() => label('chapter-title');
    IconButton playPause() => t.widget<IconButton>(key('play-pause'));
    Future<void> setPlaying(bool on) async {
      if ((playPause().tooltip == 'Pause') != on) await tap(key('play-pause'));
    }

    // A bottom bar on a phone, a side rail on a wide window.
    Future<void> tab(String name) => tap(
      find.descendant(
        of: find.byWidgetPredicate(
          (w) => w is NavigationBar || w is NavigationRail,
        ),
        matching: find.text(name),
      ),
    );

    await seed();
    await app.runKotoba(
      credentialStore: MemoryCredentialStore()
        ..value = const Credentials('e2e-phone', 'secret'),
    );
    await wait(3000);

    // The app opens on the Library.
    expect(find.text('Scan code'), findsNothing); // not on the pairing screen
    expect(key('offline-strip'), findsOneWidget);

    // ---- Downloads: both books, the header counts what it lists.
    await tab('Downloads');
    expect(key('book-$full'), findsOneWidget);
    expect(key('parts-$gap'), findsOneWidget);
    expect(label('storage-total'), startsWith('1 book · '));

    // ---- Library: only the books on this phone, not "can't reach".
    await tab('Library');
    expect(key('library-unreachable'), findsNothing);
    expect(key('offline-strip'), findsOneWidget);
    expect(find.text('Full Book'), findsWidgets);
    expect(find.text('Gap Book'), findsWidgets); // partly saved: it plays
    expect(find.text('Not On The Phone'), findsNothing); // only what plays
    // Selecting is for downloading: not offered without the computer.
    expect(key('select-button'), findsNothing);

    // ---- Settings: a desktop setting changes offline, pending until later.
    await tab('Settings');
    expect(find.text('Looking for your computer…'), findsOneWidget);
    await tap(key('listening-settings'));
    await tap(key('skip-back-pick'));
    await tap(find.text('10 seconds').last);
    expect(find.text('Sent to your computer when in reach'), findsOneWidget);
    await tap(find.byTooltip('Back'));

    // ---- Play the complete book.
    await tab('Downloads');
    await tap(key('book-$full'), 2500);
    expect(key('play-pause'), findsOneWidget);
    expect(
      t.widget<IconButton>(key('skip-back')).tooltip,
      'Back 10 seconds', // the setting changed offline applies
    );
    await setPlaying(true);
    final a = elapsed();
    await wait(4000);
    expect(elapsed(), greaterThan(a), reason: 'playback advances');
    expect(key('stream-status'), findsNothing);

    // Skip forward 30 s, back 10 s.
    var before = elapsed();
    await tap(key('skip-fwd'), 1500);
    expect(elapsed(), greaterThanOrEqualTo(before + 25));
    before = elapsed();
    await tap(key('skip-back'), 1500);
    expect(elapsed(), lessThan(before));

    // Chapters: pick from the list; next; previous right after it (within
    // 3 s of the chapter start) goes back a chapter.
    await tap(key('chapters'), 1000);
    await tap(key('chapter-0'), 1500);
    expect(chapter(), 'Opening');
    await tap(key('next-chapter'), 1000);
    expect(chapter(), 'Middle');
    await tap(key('prev-chapter'), 1000);
    expect(chapter(), 'Opening');
    await tap(key('chapters'), 1000);
    await tap(key('chapter-2'), 1500);
    expect(chapter(), 'Ending');

    // Speed.
    await tap(key('speed'), 1000);
    final speed = label('speed-value');
    await tap(key('speed-up'));
    expect(label('speed-value'), isNot(speed));
    await t.tapAt(const Offset(10, 10));
    await wait(1000);

    // Sleep timer: set, then cancel.
    await tap(key('sleep'), 1000);
    await tap(key('sleep-5'));
    expect(
      find.descendant(of: key('sleep'), matching: find.text('Sleep')),
      findsNothing,
    );
    await tap(key('sleep'), 1000);
    await tap(key('sleep-cancel'));
    expect(
      find.descendant(of: key('sleep'), matching: find.text('Sleep')),
      findsOneWidget,
    );

    // Bookmark, saved offline.
    await tap(key('bookmark'), 1000);
    expect(find.text('Bookmark saved'), findsOneWidget);
    await wait(4500); // let the snackbar go

    // Read-along text, from the copy on the phone.
    expect(find.textContaining('Part '), findsWidgets);

    // Exports need the computer.
    await tap(key('more'), 1000);
    expect(find.text('Needs your computer'), findsWidgets);
    await t.tapAt(const Offset(10, 10));
    await wait(1000);

    // Close to the mini player; reopening keeps the place.
    await setPlaying(false);
    final kept = elapsed();
    await tap(key('player-close'), 1500);
    expect(key('mini-player'), findsOneWidget);
    await tap(key('book-$full'), 2000);
    expect((elapsed() - kept).abs(), lessThanOrEqualTo(1));
    await tap(key('player-close'), 1500);

    // Listening here counts in the Library: Continue, started.
    await tab('Library');
    expect(key('continue-$full'), findsOneWidget);
    // How far, from the phone's own position and the book's parts (not
    // just "In progress").
    for (var i = 0; i < 20; i++) {
      final cap = find.byKey(Key('continue-read-$full'));
      if (cap.evaluate().isNotEmpty &&
          RegExp(
            r'% read$|^Finished$',
          ).hasMatch(t.widget<Text>(cap).data ?? '')) {
        break;
      }
      await wait(250);
    }
    // (The 36 s test book was played into its last chapter: often to the
    // end, which is "Finished".)
    expect(
      t.widget<Text>(find.byKey(Key('continue-read-$full'))).data,
      matches(RegExp(r'% read$|^Finished$')),
    );
    // Started: only the gap book (not played yet) is still "Not started".
    expect(find.text('Not started  1'), findsOneWidget);
    await tab('Downloads');

    // ---- The book with a gap: playback goes past the missing parts.
    await tap(key('parts-$gap'), 2500);
    await setPlaying(true);
    // The jump past the missing parts is said, briefly.
    var said = false;
    for (var i = 0; i < 14 && !said; i++) {
      await wait(500);
      said = find.text(skippedUnsavedMessage).evaluate().isNotEmpty;
    }
    expect(said, isTrue, reason: 'the skip is announced');
    await wait(2000);
    expect(
      find.text(notSavedMessage),
      findsNothing,
      reason: 'should skip the parts that are not saved',
    );
    // Parts 1-2 (about 40 s by estimate) are skipped: well past part 0's 3 s.
    expect(elapsed(), greaterThan(20));
    await setPlaying(false);

    // Look at the complete book without playing it, then close it: the gap
    // book stays loaded (and nothing is rebuilt mid-frame).
    await tap(key('player-close'), 1500);
    await tap(key('book-$full'), 2000);
    await tap(key('player-close'), 1500);
    expect(key('mini-player'), findsOneWidget);
  }, timeout: const Timeout(Duration(minutes: 5)));
}
