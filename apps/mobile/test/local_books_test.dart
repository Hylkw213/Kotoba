// Books the phone read by itself: kept, played with the phone's voice, and
// never mentioned to the computer.
import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:kotoba_companion/app.dart';
import 'package:kotoba_companion/epub/epub_import.dart';
import 'package:kotoba_companion/epub/zip_file.dart';
import 'package:kotoba_companion/player/logic/bookmark_anchor.dart';
import 'package:kotoba_companion/player/player_controller.dart';
import 'package:kotoba_companion/player/player_host.dart';
import 'package:kotoba_companion/player/player_screen.dart';
import 'package:kotoba_companion/player/player_store.dart';
import 'package:kotoba_companion/protocol/book_text.dart';
import 'package:kotoba_companion/protocol/listening_session.dart';
import 'package:kotoba_companion/protocol/models.dart';
import 'package:kotoba_companion/storage/stores.dart' show UploadStatus;
import 'package:kotoba_companion/state/add_books.dart';
import 'package:kotoba_companion/state/app_state.dart';
import 'package:kotoba_companion/state/bookmark_repository.dart';
import 'package:kotoba_companion/state/listening_repository.dart';
import 'package:kotoba_companion/state/local_books.dart';
import 'package:kotoba_companion/state/phone_voices.dart';
import 'package:kotoba_companion/storage/bookmark_store.dart';
import 'package:kotoba_companion/storage/listening_store.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'bookmarks_test.dart' show DesktopApi;
import 'library_offline_test.dart' show openLibrary;
import 'ui_overhaul_test.dart' show dl;
import 'support/epub_builder.dart';
import 'support/fake_player.dart';
import 'support/fake_speaker.dart';
import 'widget_test.dart' show makeDeps;

Future<(Deps, FakeSpeaker, DesktopApi)> _deps(
  ConnStatus status, {
  PhoneVoiceMode mode = PhoneVoiceMode.auto,
}) async {
  final base = await makeDeps(status);
  final prefs = await SharedPreferences.getInstance();
  final speaker = FakeSpeaker();
  final voices = PhoneVoices(prefs: prefs, speaker: speaker);
  await voices.setMode(mode);
  final api = DesktopApi();
  final host = PlayerHost(
    app: base.app,
    store: PlayerStore(prefs),
    phoneVoices: voices,
    texts: base.downloads.texts,
    local: base.downloads.local,
    streamPlayer: () => FakeAudioPlayer((_) => 2),
    bookmarks: BookmarkRepository(store: BookmarkStore(prefs), api: () => api),
  );
  addTearDown(host.close);
  return (
    Deps(
      app: base.app,
      downloads: base.downloads,
      uploads: base.uploads,
      tracker: base.tracker,
      player: host,
      child: const SizedBox(),
    ),
    speaker,
    api,
  );
}

String _file(Deps d, List<int> bytes, [String name = 'mill.epub']) =>
    (File('${d.downloads.baseDir.path}/$name')..writeAsBytesSync(bytes)).path;

Future<void> _pass(WidgetTester t, bool Function() ok) async {
  for (var i = 0; i < 200 && !ok(); i++) {
    await t.runAsync(
      () => Future<void>.delayed(const Duration(milliseconds: 10)),
    );
    await t.pump(const Duration(milliseconds: 50));
  }
  expect(ok(), isTrue);
}

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  group('kept on the phone', () {
    late Directory dir;
    late LocalBooks books;
    setUp(() {
      dir = Directory.systemTemp.createTempSync('kotoba-local');
      books = LocalBooks(baseDir: dir);
    });
    tearDown(() => dir.deleteSync(recursive: true));
    String file(List<int> b) =>
        (File('${dir.path}/in.epub')..writeAsBytesSync(b)).path;
    List<FileSystemEntity> left() =>
        Directory('${dir.path}/local_books').listSync();

    test('added once, there after a restart, removed whole', () async {
      final seen = <double>[];
      final doc = await books.add(
        file(smallBook()),
        filename: 'mill.epub',
        onProgress: seen.add,
      );
      expect(doc.title, 'The Mill and the River');
      expect(doc.author, 'An Author');
      expect(doc.language, 'en');
      expect(LocalBooks.owns(doc.id), isTrue);
      expect(seen.last, 1);
      final again = await books.add(file(smallBook()), filename: 'x.epub');
      expect(again.id, doc.id);
      expect(books.docs, hasLength(1));

      final later = LocalBooks(baseDir: dir);
      expect(later.docs.single.title, doc.title);
      expect(later.coverFile(doc.id).existsSync(), isTrue);
      expect(later.bookFile(doc.id).readAsBytesSync(), smallBook());
      expect(later.progressAt(doc.id, 'b0:s0'), 0);
      await later.remove(doc.id);
      expect(left(), isEmpty);
    });

    test('at the last sentence that is read it is finished', () async {
      Map<String, List<int>> files(String body) => {
        'mimetype': utf8.encode('application/epub+zip'),
        'META-INF/container.xml': utf8.encode(
          '<container><rootfiles><rootfile full-path="c.opf"/></rootfiles>'
          '</container>',
        ),
        'c.opf': utf8.encode(
          '<package><metadata/><manifest><item id="a" href="a.xhtml" '
          'media-type="application/xhtml+xml"/></manifest>'
          '<spine><itemref idref="a"/></spine></package>',
        ),
        'a.xhtml': utf8.encode('<html><body>$body</body></html>'),
      };
      const read = '<p>It was short. It was good. It ended.</p>';
      const notes =
          '<aside epub:type="footnotes"><p>A note. One more.</p></aside>';
      for (final body in [read, '$read$notes']) {
        final doc = await books.add(
          file(zipOf(files(body))),
          filename: 'short.epub',
        );
        for (final b in [books, LocalBooks(baseDir: dir)]) {
          expect(b.progressAt(doc.id, 'b0:s1'), lessThan(0.5));
          expect(b.progressAt(doc.id, 'b0:s2'), 1);
        }
      }
      // Kept by an earlier version, which didn't write where reading ends.
      final doc = books.docs.last;
      final about = File('${dir.path}/local_books/${doc.id}/book.json');
      final json = jsonDecode(about.readAsStringSync()) as Map;
      about.writeAsStringSync(jsonEncode(json..remove('last_read')));
      expect(LocalBooks(baseDir: dir).progressAt(doc.id, 'b0:s2'), 1);
    });

    test('its pictures come from the phone, and nothing else does', () async {
      final sample = File('../../samples/outline-images.epub');
      final doc = await books.add(sample.path, filename: 'i.epub');
      final text = BookText.fromJson(
        jsonDecode(File(books.bookTextPath(doc.id)).readAsStringSync())
            as Map<String, dynamic>,
      );
      expect(text.images, isNotEmpty);
      for (final i in text.images) {
        final bytes = (await books.readImage(doc.id, i.name))!;
        expect(imageInfo(bytes)!.width, i.width);
      }
      expect(await books.readImage(doc.id, '../book.json'), isNull);
    });

    test('a file that is refused leaves nothing behind', () async {
      final good = smallBook();
      for (final bad in [
        good.sublist(0, good.length ~/ 2),
        'no zip at all, just some text'.codeUnits,
        epubOf({'a.xhtml': page('')}),
      ]) {
        await expectLater(
          books.add(file(bad), filename: 'x.epub'),
          throwsA(isA<EpubProblem>()),
        );
        expect(left(), isEmpty);
      }
      expect(books.docs, isEmpty);
      // And the next one is fine.
      await books.add(file(good), filename: 'x.epub');
      expect(books.docs, hasLength(1));
    });

    test('an import cut short by the app closing is cleared away', () {
      Directory('${dir.path}/local_books/phone-1').createSync(recursive: true);
      expect(LocalBooks(baseDir: dir).docs, isEmpty);
      expect(left(), isEmpty);
    });
  });

  for (final mode in PhoneVoiceMode.values) {
    test('the phone voice reads it, also set to ${mode.name}', () async {
      final (d, speaker, _) = await _deps(ConnStatus.connected, mode: mode);
      final doc = await d.downloads.local.add(
        _file(d, smallBook()),
        filename: 'mill.epub',
      );
      final c = await d.player!.openStream(doc);
      expect(c.error, isNull);
      expect(c.phoneVoice.inUse, isTrue);
      unawaited(c.play());
      for (var i = 0; i < 100 && speaker.said.length < 3; i++) {
        await Future<void>.delayed(const Duration(milliseconds: 10));
      }
      expect(speaker.said.take(3), [
        'The Mill',
        'Mr. Smith walked slowly home.',
        'It was late.',
      ]);
      expect(speaker.said, isNot(contains('1. Not really.')));
      expect(c.chapterTitle, 'The Mill');
      // Nothing about it is told to the computer.
      expect(c.syncer, isNull);
      expect(c.nowPlaying, isNull);
      await c.seekTo(c.map!.msForSentenceOrNext('b0:s5', 0)!);
      c.onBackground();
      await pumpEventQueue();
      expect(d.player!.store.pending(), isEmpty);
      final at = d.player!.store.position(PlayerHost.streamId(doc.id))!;
      expect(at.sentenceId, startsWith('b0:s'));
      expect((await d.player!.lastBook())?.title, doc.title);
    });
  }

  test('bookmarks and stats of it stay here, also when pairing anew', () async {
    final (d, _, api) = await _deps(ConnStatus.connected);
    final repo = d.player!.bookmarks!;
    const spot = BookmarkAnchor(sentenceId: 'b0:s1', offsetS: 0, quote: 'q');
    repo.add('phone-1', spot);
    repo.add('d1', spot);
    await repo.sync();
    expect(api.rows.values.map((b) => b.docId), ['d1']);
    expect(repo.hasPending, isFalse);
    await repo.clear();
    expect(repo.forDoc('d1'), isEmpty);
    expect(repo.forDoc('phone-1'), hasLength(1));
    final prefs = await SharedPreferences.getInstance();
    final later = BookmarkRepository(
      store: BookmarkStore(prefs),
      api: () => null,
    );
    expect(later.forDoc('phone-1'), hasLength(1));

    final stats = ListeningRepository(
      store: ListeningStore(prefs),
      api: () => null,
    );
    final now = DateTime.now().toUtc();
    stats.record(
      PhoneSession(
        id: 's',
        docId: 'phone-1',
        device: 'phone',
        startedAt: now.toIso8601String(),
        endedAt: now.toIso8601String(),
        listenedS: 60,
        contentS: 60,
        dirty: true,
      ),
    );
    expect(stats.hasPending, isFalse);
  });

  group('in the Library', () {
    testWidgets('a waiting EPUB can be read here, and is still sent later', (
      t,
    ) async {
      final (d, _, _) = await _deps(ConnStatus.searching);
      await t.runAsync(
        () => d.uploads.enqueue(_file(d, smallBook()), name: 'mill.epub'),
      );
      await openLibrary(t, d);
      // A book in the library, not a list of uploads.
      expect(find.text('Waits for your computer'), findsOneWidget);
      expect(find.text('Sending to your computer'), findsNothing);
      await t.tap(find.text('Waits for your computer'));
      await t.pumpAndSettle();
      final read = find.text('Read on this phone');
      expect(read, findsOneWidget);
      await t.tap(read);
      await _pass(t, () => find.byType(PlayerScreen).evaluate().isNotEmpty);
      expect(d.uploads.items, hasLength(1));
      expect(d.downloads.local.docs, hasLength(1));
      await t.runAsync(() => d.player!.close());
    });

    testWidgets('a file that could not be sent says so on its book (#286)', (
      t,
    ) async {
      final (d, _, _) = await _deps(ConnStatus.searching);
      await t.runAsync(
        () => d.uploads.enqueue(_file(d, smallBook()), name: 'mill.epub'),
      );
      final sent = await t.runAsync(
        () => d.uploads.enqueue(_file(d, smallBook()), name: 'gone.epub'),
      );
      expect(sent, isNull);
      d.uploads.items.last
        ..status = UploadStatus.failed
        ..error = 'This file is too big for your computer.';
      d.uploads.items.first.status = UploadStatus.done;
      await openLibrary(t, d);
      // Sent: the computer's book from now on, nothing here.
      expect(find.text('mill'), findsNothing);
      await t.tap(find.text("Couldn't send"));
      await t.pumpAndSettle();
      expect(
        find.text('This file is too big for your computer.'),
        findsOneWidget,
      );
      await t.tap(find.text("Don't send"));
      await _pass(t, () => d.uploads.waiting.isEmpty);
      await t.pumpAndSettle();
      expect(d.uploads.waiting, isEmpty);
      expect(find.text("Couldn't send"), findsNothing);
    });

    testWidgets('a damaged one says so', (t) async {
      final (d, _, _) = await _deps(ConnStatus.searching);
      final bad = smallBook().sublist(0, 900);
      await t.runAsync(() => d.uploads.enqueue(_file(d, bad), name: 'b.epub'));
      await openLibrary(t, d);
      await t.tap(find.text('Waits for your computer'));
      await t.pumpAndSettle();
      await t.tap(find.text('Read on this phone'));
      await _pass(
        t,
        () => find.text(EpubProblem.damaged.message).evaluate().isNotEmpty,
      );
    });

    testWidgets('connected: books are sent as before', (t) async {
      final (d, _, _) = await _deps(ConnStatus.connected);
      await openLibrary(t, d);
      expect(find.text('Read on this phone'), findsNothing);
    });

    testWidgets('a book added under Full audio shows: the Library goes to '
        'All books (#344)', (t) async {
      final (d, _, _) = await _deps(ConnStatus.searching);
      const heard = DocSummary(
        id: 'h',
        title: 'Heard',
        filename: 'h.epub',
        format: 'epub',
        status: 'ready',
        hasCover: false,
      );
      await t.runAsync(() => d.downloads.library.add(heard));
      d.downloads.downloads.add(dl('h', 'm4b'));
      await openLibrary(t, d);
      expect(find.text('Full audio  1'), findsOneWidget);
      final doc = (await t.runAsync(
        () =>
            d.downloads.local.add(_file(d, smallBook()), filename: 'mill.epub'),
      ))!;
      await t.pumpAndSettle();
      expect(find.text('All books  2'), findsOneWidget);
      expect(find.text(doc.title), findsWidgets);
    });

    testWidgets('its menu sends it to the computer or removes it', (t) async {
      final (d, _, _) = await _deps(ConnStatus.searching);
      final doc = (await t.runAsync(
        () =>
            d.downloads.local.add(_file(d, smallBook()), filename: 'mill.epub'),
      ))!;
      await openLibrary(t, d);
      expect(find.text('Only on this phone'), findsOneWidget);
      expect(find.byKey(const Key('library-unreachable')), findsNothing);

      await t.longPress(find.text(doc.title).last);
      await t.pumpAndSettle();
      await t.tap(find.text('Send to computer'));
      await _pass(t, () => d.uploads.items.isNotEmpty);
      expect(d.uploads.items.single.name, 'mill.epub');
      await t.pumpAndSettle();
      expect(d.downloads.local.docs, hasLength(1)); // stays

      await t.longPress(find.text(doc.title).last);
      await t.pumpAndSettle();
      await t.tap(find.text('Remove from this phone'));
      await t.pumpAndSettle();
      await t.tap(find.byKey(const Key('confirm-remove')));
      await _pass(t, () => d.downloads.local.docs.isEmpty);
      await t.pumpAndSettle();
      expect(find.text(doc.title), findsNothing);
    });

    testWidgets('selecting is for the books of the computer', (t) async {
      final (d, _, _) = await _deps(ConnStatus.connected);
      await t.runAsync(
        () =>
            d.downloads.local.add(_file(d, smallBook()), filename: 'mill.epub'),
      );
      await openLibrary(t, d, tab: 'Computer');
      // Only the computer's books are there.
      expect(find.text('The Mill and the River'), findsNothing);
      await t.tap(find.byKey(const Key('select-button')));
      await t.pumpAndSettle();
      await t.tap(find.byKey(const Key('select-all')));
      await t.pumpAndSettle();
      expect(find.text('2 selected'), findsOneWidget); // the computer's two
    });
  });

  group('without a computer', () {
    Future<(Deps, FakeSpeaker)> alone() async {
      final (d, speaker, _) = await _deps(ConnStatus.unpaired);
      d.app
        ..desktop = null
        ..credentials = null;
      return (d, speaker);
    }

    void upright(WidgetTester t) {
      t.view.physicalSize = const Size(1080, 2400);
      t.view.devicePixelRatio = 2.8125;
      addTearDown(t.view.reset);
    }

    testWidgets('the first screen offers both; a book opens the app', (
      t,
    ) async {
      final (d, speaker) = await alone();
      upright(t);
      await t.pumpWidget(KotobaApp(deps: d));
      await t.pumpAndSettle();
      expect(find.byKey(const Key('start-add')), findsOneWidget);
      expect(find.byType(NavigationBar), findsNothing);
      await t.tap(find.byKey(const Key('start-pair')));
      await t.pumpAndSettle();
      expect(find.text('Pair with Kotoba on your computer'), findsOneWidget);
      await t.pageBack();
      await t.pumpAndSettle();

      final said = await t.runAsync(
        () => addBooks(d.uploads, d.downloads.local, [
          (path: _file(d, smallBook()), name: 'mill.epub', mime: null),
        ]),
      );
      expect(said, 'Added “The Mill and the River”.');
      expect(d.uploads.items, isEmpty);
      await t.pumpAndSettle();
      expect(find.byKey(const Key('start-add')), findsNothing);
      expect(find.text('Only on this phone'), findsOneWidget);
      expect(find.byKey(const Key('offline-strip')), findsNothing);
      expect(find.byTooltip('Add a book'), findsOneWidget);

      await t.tap(find.text('The Mill and the River').last);
      await _pass(t, () => find.byType(PlayerScreen).evaluate().isNotEmpty);
      await _pass(t, () => d.player!.current?.map != null);
      unawaited(d.player!.current!.play());
      await _pass(t, () => speaker.said.contains('It was late.'));
      await t.runAsync(() => d.player!.close());
    });

    testWidgets('another book opened over the player: the screen of the '
        'closed one goes, and nothing breaks (#344)', (t) async {
      final (d, _) = await alone();
      upright(t);
      final books = await t.runAsync(() async {
        await addBooks(d.uploads, d.downloads.local, [
          (path: _file(d, smallBook()), name: 'mill.epub', mime: null),
          (
            path: _file(
              d,
              epubOf({
                'a.xhtml': page('<h1>Fog</h1><p>Grey all day.</p>'),
              }, title: 'The Fog'),
              'fog.epub',
            ),
            name: 'fog.epub',
            mime: null,
          ),
        ]);
        return d.downloads.local.docs;
      });
      final mill = books!.firstWhere((b) => b.title.contains('Mill'));
      final fog = books.firstWhere((b) => b.title == 'The Fog');
      await t.pumpWidget(KotobaApp(deps: d));
      await t.pumpAndSettle();
      final host = d.player!;
      final nav = t.state<NavigatorState>(find.byType(Navigator).first);

      Future<PlayerController> playing(DocSummary b) async {
        final c = (await t.runAsync(() => host.openStream(b)))!;
        await t.runAsync(c.play);
        return c;
      }

      Future<void> settle() async {
        for (var i = 0; i < 10; i++) {
          await t.runAsync(
            () => Future<void>.delayed(const Duration(milliseconds: 10)),
          );
          await t.pump(const Duration(milliseconds: 100));
        }
      }

      // Under another screen (a bookmark of another book, two screens).
      final a = await playing(mill);
      unawaited(nav.push(playerRoute(a)));
      await settle();
      final b = await playing(fog);
      expect(a.isClosed, isTrue);
      unawaited(nav.push(playerRoute(b)));
      await settle();
      expect(find.byType(PlayerScreen, skipOffstage: false), findsOneWidget);
      nav.pop();
      await settle();
      expect(t.takeException(), isNull);
      expect(find.byType(PlayerScreen, skipOffstage: false), findsNothing);

      // On top (the computer said to play another book): it shows nothing
      // of the closed one, and closes.
      unawaited(nav.push(playerRoute(b)));
      await settle();
      final c = await playing(mill);
      expect(b.isClosed, isTrue);
      await settle();
      expect(t.takeException(), isNull);
      expect(find.byKey(const Key('player-closed')), findsOneWidget);
      await t.tap(find.byTooltip('Close'));
      await settle();
      expect(t.takeException(), isNull);
      expect(find.byType(PlayerScreen, skipOffstage: false), findsNothing);
      // A closed one is never shown.
      await t.runAsync(c.close);
      unawaited(showPlayer(t.element(find.byType(NavigationBar)), c));
      await settle();
      expect(find.byType(PlayerScreen, skipOffstage: false), findsNothing);
      await t.runAsync(() => host.close());
    });

    testWidgets('a book the computer opens takes the place of the one whose '
        'page is in front', (t) async {
      final (d, _) = await alone();
      upright(t);
      final books = await t.runAsync(() async {
        await addBooks(d.uploads, d.downloads.local, [
          (path: _file(d, smallBook()), name: 'mill.epub', mime: null),
          (
            path: _file(
              d,
              epubOf({
                'a.xhtml': page('<h1>Fog</h1><p>Grey all day.</p>'),
              }, title: 'The Fog'),
              'fog.epub',
            ),
            name: 'fog.epub',
            mime: null,
          ),
        ]);
        return d.downloads.local.docs;
      });
      final mill = books!.firstWhere((b) => b.title.contains('Mill'));
      final fog = books.firstWhere((b) => b.title == 'The Fog');
      await t.pumpWidget(KotobaApp(deps: d));
      await t.pumpAndSettle();
      final host = d.player!;
      final nav = t.state<NavigatorState>(find.byType(Navigator).first);
      Future<void> settle() async {
        for (var i = 0; i < 10; i++) {
          await t.runAsync(
            () => Future<void>.delayed(const Duration(milliseconds: 10)),
          );
          await t.pump(const Duration(milliseconds: 100));
        }
      }

      void shows(DocSummary b) {
        expect(t.takeException(), isNull);
        expect(find.byKey(const Key('player-closed')), findsNothing);
        expect(find.byType(PlayerScreen, skipOffstage: false), findsOneWidget);
        expect(
          t.widget<Text>(find.byKey(const Key('player-headline'))).data,
          b.title,
        );
      }

      // Its page is open and it was played; then one only looked at.
      for (final (from, to, played) in [
        (mill, fog, true),
        (mill, fog, false),
      ]) {
        final a = (await t.runAsync(
          () => host.openStream(from, preview: !played),
        ))!;
        if (played) await t.runAsync(a.play);
        unawaited(nav.push(playerRoute(a)));
        await _pass(
          t,
          () => find.byKey(const Key('player-headline')).evaluate().isNotEmpty,
        );
        final b = (await t.runAsync(() => host.openDoc(to.id)))!;
        expect(a.isClosed, isTrue);
        await settle();
        shows(to);
        expect(b.isClosed, isFalse);
        nav.pop();
        await settle();
        expect(find.byType(PlayerScreen, skipOffstage: false), findsNothing);
      }

      // Stopped with its page open; then the last book is picked up again.
      final a = (await t.runAsync(() => host.openStream(mill)))!;
      unawaited(nav.push(playerRoute(a)));
      await settle();
      await t.runAsync(host.close);
      await settle();
      expect(find.byKey(const Key('player-closed')), findsOneWidget);
      await t.runAsync(host.resumeLast);
      await settle();
      shows(mill);
      await t.runAsync(host.close);
      await t.pumpWidget(const SizedBox());
    });

    testWidgets('a book listened to is in progress once its page is closed or '
        'it is paused', (t) async {
      final (d, _) = await alone();
      final doc = (await t.runAsync(
        () =>
            d.downloads.local.add(_file(d, smallBook()), filename: 'mill.epub'),
      ))!;
      await openLibrary(t, d);
      expect(find.text('Only on this phone'), findsOneWidget);
      await t.tap(find.text(doc.title).last);
      await _pass(t, () => d.player!.current?.map != null);
      final c = d.player!.current!;
      await t.runAsync(c.play);
      await t.runAsync(() => c.seekTo(3000));
      await t.pump();
      await t.tap(find.byKey(const Key('player-close')));
      await _pass(t, () => find.byType(PlayerScreen).evaluate().isEmpty);
      await _pass(t, () => find.textContaining('% read').evaluate().isNotEmpty);
      expect(find.text('Continue'), findsOneWidget);
      expect(find.text('Only on this phone'), findsNothing);

      // Going on from the mini player, until it is paused there.
      final before = d.player!.store.position(c.download.exportId)!;
      var told = 0;
      d.player!.addListener(() => told++);
      await t.runAsync(() => c.seekTo(before.ms + 2000));
      expect(told, 0);
      await t.runAsync(c.pause);
      await t.pump();
      expect(told, 1);
      expect(
        d.player!.store.position(c.download.exportId)!.ms,
        greaterThan(before.ms),
      );
      await t.runAsync(() => d.player!.close());
    });

    testWidgets('Settings make sense', (t) async {
      final (d, _) = await alone();
      await t.runAsync(
        () =>
            d.downloads.local.add(_file(d, smallBook()), filename: 'mill.epub'),
      );
      await openLibrary(t, d);
      await t.tap(find.text('Settings').last);
      await t.pumpAndSettle();
      expect(find.byKey(const Key('pair-computer')), findsOneWidget);
      expect(find.byKey(const Key('reconnect')), findsNothing);
      expect(find.byKey(const Key('computer')), findsNothing);
      await t.tap(find.byKey(const Key('about')));
      await t.pumpAndSettle();
      expect(find.byKey(const Key('app-version')), findsOneWidget);
    });

    testWidgets('removing the last book brings the first screen back', (
      t,
    ) async {
      final (d, _) = await alone();
      final doc = (await t.runAsync(
        () =>
            d.downloads.local.add(_file(d, smallBook()), filename: 'mill.epub'),
      ))!;
      await openLibrary(t, d);
      await t.longPress(find.text(doc.title).last);
      await t.pumpAndSettle();
      expect(find.text('Send to computer'), findsNothing);
      await t.tap(find.text('Remove from this phone'));
      await t.pumpAndSettle();
      await t.tap(find.byKey(const Key('confirm-remove')));
      await _pass(
        t,
        () => find.byKey(const Key('start-add')).evaluate().isNotEmpty,
      );
    });

    test(
      'a scan waits for a computer, an EPUB does not, bad files say why',
      () async {
        final (d, _) = await alone();
        final scan = _file(
          d,
          File('../../samples/scanned.pdf').readAsBytesSync(),
          'scan.pdf',
        );
        final junk = _file(d, '%PDF-1.4 hi'.codeUnits, 'a.pdf');
        final said = await addBooks(d.uploads, d.downloads.local, [
          (path: _file(d, smallBook()), name: 'mill.epub', mime: null),
          (path: scan, name: 'scan.pdf', mime: null),
          (path: junk, name: 'fake.epub', mime: null),
        ]);
        expect(said, contains('Added “The Mill and the River”.'));
        expect(said, contains(EpubProblem.scanned.message));
        expect(said, contains('Your computer can read it.'));
        expect(said, contains('once this phone is paired'));
        expect(said, contains(EpubProblem.notEpub.message));
        expect([for (final i in d.uploads.items) i.name], ['scan.pdf']);
        expect(d.downloads.local.importing.value, isNull);
      },
    );

    test('a protected PDF waits for a computer too', () async {
      final (d, _) = await alone();
      final pdf = latin1
          .decode(File('../../samples/outline.pdf').readAsBytesSync())
          .replaceFirst(
            RegExp(r'trailer\s*<<'),
            'trailer << /Encrypt << /Filter /Standard >> ',
          );
      final said = await addBooks(d.uploads, d.downloads.local, [
        (
          path: _file(d, latin1.encode(pdf), 'x.pdf'),
          name: 'x.pdf',
          mime: null,
        ),
      ]);
      expect(said, startsWith(EpubProblem.locked.message));
      expect(said, contains('Your computer can read it, unless a password'));
      expect([for (final i in d.uploads.items) i.name], ['x.pdf']);
    });

    test('a PDF with text is read here (#344)', () async {
      final (d, _) = await alone();
      final pdf = _file(
        d,
        File('../../samples/outline.pdf').readAsBytesSync(),
        'annex.pdf',
      );
      final said = await addBooks(d.uploads, d.downloads.local, [
        (path: pdf, name: 'annex.pdf', mime: null),
      ]);
      expect(said, 'Added “The Annex Diaries (sample outline PDF)”.');
      expect(d.uploads.items, isEmpty);
      final doc = d.downloads.local.docs.single;
      expect(doc.format, 'pdf');
      expect(d.downloads.local.bookFile(doc.id).existsSync(), isTrue);
      expect(File(d.downloads.local.chunksPath(doc.id)).existsSync(), isTrue);
    });

    testWidgets('forgetting the computer keeps the books and their place', (
      t,
    ) async {
      final (d, _, _) = await _deps(ConnStatus.connected);
      final doc = (await t.runAsync(
        () =>
            d.downloads.local.add(_file(d, smallBook()), filename: 'mill.epub'),
      ))!;
      final id = PlayerHost.streamId(doc.id);
      await d.player!.store.savePosition(
        id,
        3000,
        DateTime(2026),
        sentenceId: 'b0:s3',
      );
      await openLibrary(t, d, tab: 'Computer');
      expect(find.text('Moby Dick'), findsWidgets);
      await t.runAsync(() => d.app.forget());
      await t.pumpAndSettle();
      // The app goes on with what is on the phone, not the old library.
      await t.tap(find.byKey(const Key('computer-close')));
      await t.pumpAndSettle();
      expect(find.text('Moby Dick'), findsNothing);
      expect(find.text(doc.title), findsWidgets);
      expect(d.player!.store.position(id)?.sentenceId, 'b0:s3');
    });

    testWidgets('Settings and Downloads make sense', (t) async {
      final (d, _) = await alone();
      await t.runAsync(
        () =>
            d.downloads.local.add(_file(d, smallBook()), filename: 'mill.epub'),
      );
      await openLibrary(t, d);
      await t.tap(find.text('Downloads').last);
      await t.pumpAndSettle();
      expect(find.text('No downloads'), findsOneWidget);
      await t.tap(find.text('Settings').last);
      await t.pumpAndSettle();
      expect(find.byKey(const Key('pair-computer')), findsOneWidget);
      expect(find.byKey(const Key('reconnect')), findsNothing);
      expect(find.byKey(const Key('computer')), findsNothing);
      await t.tap(find.byKey(const Key('about')));
      await t.pumpAndSettle();
      expect(find.byKey(const Key('app-version')), findsOneWidget);
    });
  });
}
