// An EPUB read on the phone itself, on Android: the real app, engine and
// player, and no computer.
//
//   flutter test integration_test/local_epub_test.dart \
//     -d <emulator> --dart-define=KOTOBA_THROWAWAY=1 \
//     [--dart-define=KOTOBA_EPUB=/a/readable/path.epub]
//     [--dart-define=KOTOBA_ALONE=1]   never paired with any computer
//
// It replaces the app's pairing, so use an emulator.
import 'dart:io';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:integration_test/integration_test.dart';
import 'package:kotoba_companion/app.dart';
import 'package:kotoba_companion/main.dart' as app;
import 'package:kotoba_companion/protocol/models.dart';
import 'package:kotoba_companion/state/add_books.dart';
import 'package:kotoba_companion/storage/stores.dart';
import 'package:path_provider/path_provider.dart';
import 'package:shared_preferences/shared_preferences.dart';

import '../test/support/epub_builder.dart';

void say(String s) => debugPrint('LOCAL-EPUB $s');

void main() {
  IntegrationTestWidgetsFlutterBinding.ensureInitialized();

  testWidgets('opens and reads an EPUB without a computer', (t) async {
    if (const String.fromEnvironment('KOTOBA_THROWAWAY') != '1') {
      fail('This replaces the app\'s data: see the top of this file.');
    }
    final prefs = await SharedPreferences.getInstance();
    await prefs.clear();
    const alone = String.fromEnvironment('KOTOBA_ALONE') == '1';
    final base = (await getExternalStorageDirectory())!;
    for (final d in ['local_books', 'outbox']) {
      final old = Directory('${base.path}/$d');
      if (await old.exists()) await old.delete(recursive: true);
    }
    final creds = MemoryCredentialStore();
    if (!alone) {
      await DesktopStore(prefs).save(
        const DesktopRecord(id: 'e2e-desktop', name: 'Test Computer', fp: 'ab'),
      );
      creds.value = const Credentials('device', 'secret');
    }
    await app.runKotoba(credentialStore: creds);

    Future<void> until(String what, bool Function() ok) async {
      final w = Stopwatch()..start();
      while (!ok()) {
        if (w.elapsed > const Duration(seconds: 60)) fail('never: $what');
        await t.pump(const Duration(milliseconds: 20));
      }
    }

    final first = alone
        ? find.byKey(const Key('start-add'))
        : find.byType(NavigationBar);
    await until('app', () => first.evaluate().isNotEmpty);
    final deps = Deps.of(t.element(first));
    final books = deps.downloads.local;
    const given = String.fromEnvironment('KOTOBA_EPUB');
    final file = File('${(await getTemporaryDirectory()).path}/in.epub');
    await file.writeAsBytes(
      given.isEmpty ? smallBook() : await File(given).readAsBytes(),
    );
    final w = Stopwatch();
    if (alone) {
      await t.pump(const Duration(seconds: 1));
      say('WELCOME');
      await Future<void>.delayed(const Duration(seconds: 2));
      w.start();
      // What "Add a book" does after Android's file picker.
      final said = await addBooks(deps.uploads, books, [
        (path: file.path, name: 'in.epub', mime: null),
      ]);
      say('"$said" after ${w.elapsedMilliseconds} ms');
      final title = find.text(books.docs.single.title);
      await until('the book', () => title.evaluate().isNotEmpty);
      await t.pump(const Duration(seconds: 1));
      w.reset();
      await t.tap(title.last);
    } else {
      expect(await deps.uploads.enqueue(file.path, name: 'in.epub'), isNull);
      final waiting = find.text('Waits for your computer');
      await until('the book', () => waiting.evaluate().isNotEmpty);
      await t.pump(const Duration(seconds: 1));
      await t.tap(waiting);
      final read = find.text('Read on this phone');
      await until('the menu', () => read.evaluate().isNotEmpty);
      await t.pump(const Duration(seconds: 1));
      say('WAITING');
      await Future<void>.delayed(const Duration(seconds: 2));
      w.start();
      await t.tap(read);
    }
    final host = deps.player!;
    await until('player', () => (host.preview ?? host.current) != null);
    final c = (host.preview ?? host.current)!;
    await until('text', () => c.map != null);
    final opened = w.elapsedMilliseconds;
    await c.play();
    await until('sound', () => c.playing && c.positionMs > 100);
    say('text ready after $opened ms, sound at ${w.elapsedMilliseconds} ms');
    expect(c.phoneVoice.inUse, isTrue);
    // Still goes to the computer, if there is one.
    expect(deps.uploads.items, hasLength(alone ? 0 : 1));
    await t.pump(const Duration(seconds: 1));
    say('PLAYING');
    await Future<void>.delayed(const Duration(seconds: 3));
    final from = c.positionMs;
    await c.nextChapter();
    await until('next chapter', () => c.positionMs > from);
    say('chapter "${c.chapterTitle}"');
    await c.pause();
    await t.pump();
    Navigator.of(t.element(find.byKey(const Key('play-pause')))).pop();
    for (var i = 0; i < 50; i++) {
      await t.pump(const Duration(milliseconds: 20));
    }
    await host.close();
    await t.pump(const Duration(seconds: 1));
    await until(
      'library',
      () => find.text(books.docs.single.title).evaluate().isNotEmpty,
    );
    say('LIBRARY');
    await Future<void>.delayed(const Duration(seconds: 2));
    if (alone) {
      await t.tap(find.text('Settings'));
      await t.pump(const Duration(seconds: 1));
      say('WITHOUT');
      await Future<void>.delayed(const Duration(seconds: 2));
      expect(find.byKey(const Key('pair-computer')), findsOneWidget);
    } else {
      expect(find.text('Waits for your computer'), findsOneWidget);
    }
  }, timeout: const Timeout(Duration(minutes: 5)));
}
