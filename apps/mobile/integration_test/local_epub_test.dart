// An EPUB read on the phone itself, on Android: the real app, engine and
// player, and no computer.
//
//   flutter test integration_test/local_epub_test.dart \
//     -d <emulator> --dart-define=KOTOBA_THROWAWAY=1 \
//     [--dart-define=KOTOBA_EPUB=/a/readable/path.epub]
//
// It replaces the app's pairing, so use an emulator.
import 'dart:io';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:integration_test/integration_test.dart';
import 'package:kotoba_companion/app.dart';
import 'package:kotoba_companion/main.dart' as app;
import 'package:kotoba_companion/protocol/models.dart';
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
    await DesktopStore(prefs).save(
      const DesktopRecord(id: 'e2e-desktop', name: 'Test Computer', fp: 'ab'),
    );
    final creds = MemoryCredentialStore()
      ..value = const Credentials('device', 'secret');
    await app.runKotoba(credentialStore: creds);

    Future<void> until(String what, bool Function() ok) async {
      final w = Stopwatch()..start();
      while (!ok()) {
        if (w.elapsed > const Duration(seconds: 60)) fail('never: $what');
        await t.pump(const Duration(milliseconds: 20));
      }
    }

    await until('app', () => find.byType(NavigationBar).evaluate().isNotEmpty);
    final deps = Deps.of(t.element(find.byType(NavigationBar)));
    final books = deps.downloads.local;
    for (final d in [...books.docs]) {
      await books.remove(d.id);
    }
    const given = String.fromEnvironment('KOTOBA_EPUB');
    final file = File('${(await getTemporaryDirectory()).path}/in.epub');
    await file.writeAsBytes(
      given.isEmpty ? smallBook() : await File(given).readAsBytes(),
    );
    expect(await deps.uploads.enqueue(file.path, name: 'in.epub'), isNull);
    await t.tap(
      find.descendant(
        of: find.byType(NavigationBar),
        matching: find.text('Library'),
      ),
    );
    final read = find.text('Read on this phone');
    await until('the button', () => read.evaluate().isNotEmpty);
    await t.pump(const Duration(seconds: 1));
    say('WAITING');
    await Future<void>.delayed(const Duration(seconds: 2));

    final w = Stopwatch()..start();
    await t.tap(read);
    final host = deps.player!;
    await until('player', () => (host.preview ?? host.current) != null);
    final c = (host.preview ?? host.current)!;
    await until('text', () => c.map != null);
    final opened = w.elapsedMilliseconds;
    await c.play();
    await until('sound', () => c.playing && c.positionMs > 100);
    say('text ready after $opened ms, sound at ${w.elapsedMilliseconds} ms');
    expect(c.phoneVoice.inUse, isTrue);
    expect(deps.uploads.items, hasLength(1)); // still goes to the computer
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
    expect(find.text('Read on this phone'), findsOneWidget);
  }, timeout: const Timeout(Duration(minutes: 5)));
}
