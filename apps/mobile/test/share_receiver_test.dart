import 'dart:convert';
import 'dart:io';

import 'package:flutter/services.dart';
import 'package:flutter/widgets.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:kotoba_companion/protocol/models.dart';
import 'package:kotoba_companion/state/app_state.dart';
import 'package:kotoba_companion/state/share_receiver.dart';
import 'package:kotoba_companion/state/upload_manager.dart';
import 'package:kotoba_companion/storage/stores.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'state_test.dart' show UploadFakeApi, uploadRig;

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();
  const channel = MethodChannel('app.kotoba.companion/share');
  final messenger =
      TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger;

  tearDown(() => messenger.setMockMethodCallHandler(channel, null));

  test(
    'no Activity (MissingPluginException) is tolerated, retried on resume',
    () async {
      final (_, um, _, _) = await uploadRig(null);
      final r = ShareReceiver(um);
      addTearDown(r.dispose);
      final said = <String>[];
      r.onMessage = said.add;
      // No handler registered: invokeMethod throws MissingPluginException.
      await r.start();
      expect(said, isEmpty);

      // The Activity appears with a share intent waiting.
      messenger.setMockMethodCallHandler(channel, (call) async {
        expect(call.method, 'ready');
        return [
          {'path': '/nonexistent/x.txt', 'name': 'x.txt', 'mime': 'text/plain'},
        ];
      });
      WidgetsBinding.instance.handleAppLifecycleStateChanged(
        AppLifecycleState.resumed,
      );
      await Future<void>.delayed(const Duration(milliseconds: 50));
      expect(said, ["Couldn't open “x.txt”."]);
    },
  );

  group('files from other apps', () {
    late UploadFakeApi api;
    late AppState app;
    late UploadManager um;
    late UploadQueue q;
    late Directory tmp;
    late List<String> said;

    setUp(() async {
      api = UploadFakeApi();
      (app, um, q, tmp) = await uploadRig(api);
      await app.desktopStore.saveDesktopVersion('0.3.0');
      said = [];
    });

    Map<String, String?> file(String name, List<int> bytes, [String? mime]) {
      final f = File('${tmp.path}/in-$name')..writeAsBytesSync(bytes);
      return {'path': f.path, 'name': name, 'mime': mime};
    }

    Future<void> open(List<Map<String, String?>> files) async {
      messenger.setMockMethodCallHandler(channel, (_) async => files);
      final r = ShareReceiver(um)..onMessage = said.add;
      addTearDown(r.dispose);
      await r.start();
      await pumpEventQueue();
    }

    /// Waits until everything that can be sent is (or was refused).
    Future<void> sent(UploadManager m) async {
      for (var i = 0; i < 200; i++) {
        await Future<void>.delayed(const Duration(milliseconds: 10));
        if (m.items.every(
          (i) =>
              i.status == UploadStatus.done ||
              i.status == UploadStatus.failed ||
              m.isHeld(i),
        )) {
          return;
        }
      }
      fail('still sending');
    }

    final pdf = '%PDF-1.4 hi'.codeUnits;

    test('connected: every format is sent with its own type', () async {
      await open([
        file('a.pdf', pdf),
        file('b.docx', [0x50, 0x4B, 3, 4, 0]),
        file('c.txt', utf8.encode('Hé, text')),
        file('d.markdown', utf8.encode('# Title')),
        file('download', utf8.encode('text'), 'text/plain'),
      ]);
      await sent(um);
      expect(said, ['Sending 5 books to your computer']);
      expect(api.uploaded, [
        'a.pdf',
        'b.docx',
        'c.txt',
        'd.markdown',
        'download.txt',
      ]);
      expect(api.sentAs, [
        ('application/pdf', true),
        (BookFormat.docx.mime, true),
        ('text/plain', true),
        ('text/markdown', true),
        ('text/plain', true),
      ]);
      expect(tmp.listSync(), isEmpty); // no copies left behind
    });

    test('offline: queued, survives a restart, sent on connecting', () async {
      app
        ..status = ConnStatus.searching
        ..api = null;
      await open([file('a.pdf', pdf)]);
      expect(said, [
        "Added. Your computer will process it when it's in reach.",
      ]);
      // Opened once more while it waits: still one.
      await open([file('a.pdf', pdf)]);
      expect(q.items, hasLength(1));

      final app2 =
          AppState(
              desktopStore: app.desktopStore,
              credentialStore: MemoryCredentialStore(),
            )
            ..desktop = app.desktop
            ..credentials = app.credentials;
      final um2 = UploadManager(
        queue: UploadQueue(await SharedPreferences.getInstance()),
        app: app2,
        stagingDir: tmp,
      );
      app2
        ..api = api
        ..status = ConnStatus.connected
        ..bumpLibrary();
      await pumpEventQueue();
      await sent(um2);
      expect(api.uploaded, ['a.pdf']);
      expect(api.sentAs.single.$2, isTrue);
      expect(um2.items.single.status, UploadStatus.done);
    });

    test('not paired yet: kept, and says so', () async {
      app
        ..status = ConnStatus.unpaired
        ..desktop = null;
      await open([file('a.pdf', pdf)]);
      expect(said.single, contains('once this phone is paired'));
      expect(q.items, hasLength(1));
    });

    test('an older desktop: text waits, a PDF behind it goes, and the text '
        'follows once the desktop is updated', () async {
      await app.desktopStore.saveDesktopVersion('');
      await open([file('notes.txt', 'hello'.codeUnits)]);
      expect(said.single, contains('too old for this kind of file'));
      expect(await um.enqueue(file('a.pdf', pdf)['path']!), isNull);
      await sent(um);
      expect(api.uploaded, ['in-a.pdf']);
      expect(um.isHeld(q.items.first), isTrue);
      await app.desktopStore.saveDesktopVersion('0.3.0');
      app.bumpLibrary();
      await pumpEventQueue();
      await sent(um);
      expect(api.uploaded, ['in-a.pdf', 'notes.txt']);
    });

    test('unsupported and damaged files get a clear message', () async {
      Future<String> says(Map<String, String?> f) async {
        said.clear();
        await open([f]);
        return said.single;
      }

      expect(
        await says(file('photo.jpg', [1], 'image/jpeg')),
        contains('It reads PDF'),
      );
      expect(
        await says(file('old.doc', [1], 'application/msword')),
        contains('Save it as .docx'),
      );
      expect(await says(file('a.epub', pdf)), contains('is damaged'));
      expect(await says(file('b.docx', pdf)), contains('has a password'));
      expect(await says(file('c.txt', [65, 0, 66])), contains("isn't a text"));
      expect(await says(file('d.md', [])), contains('is empty'));
      expect(await says({'error': 'text'}), contains('not a file'));
      expect(await says({'error': 'size', 'name': 'x.pdf'}), contains('big'));
      expect(await says({'error': 'unreadable', 'name': null}), isNotEmpty);
      expect(q.items, isEmpty);
    });

    test('some added, some not: says both', () async {
      await open([
        file('a.pdf', pdf),
        file('photo.jpg', [1]),
      ]);
      expect(said.single, startsWith('Sending 1 book to your computer '));
      expect(said.single, contains('“photo.jpg”'));
    });

    test('the note of a file\'s type goes with the file', () async {
      final meta = File('${tmp.path}/1.mime')..writeAsStringSync('x/y');
      await open([
        {...file('a.pdf', pdf), 'meta': meta.path},
      ]);
      expect(meta.existsSync(), isFalse);
      // The copy goes once it is sent.
      await sent(um);
      for (var i = 0; i < 100 && tmp.listSync().isNotEmpty; i++) {
        await Future<void>.delayed(const Duration(milliseconds: 10));
      }
      expect(tmp.listSync(), isEmpty);
    });

    test('a very long name is cut short in the message (#189)', () async {
      // On disk under a short name: the long one only comes from Android.
      await open([
        {
          ...file('long.jpg', [1]),
          'name': '${'x' * 30000}.jpg',
        },
      ]);
      expect(said.single, contains('“${'x' * 59}…”'));
      expect(said.single.length, lessThan(200));
    });

    test(
      'the desktop refuses a file: it says why, and nothing loops',
      () async {
        api.onUpload = (_) async => throw ApiException(415, '{}');
        await open([file('a.pdf', pdf)]);
        await sent(um);
        expect(q.items.single.status, UploadStatus.failed);
        expect(q.items.single.error, contains("can't read this file"));
      },
    );
  });

  test('text: UTF-16 is text, stray binary is not', () {
    expect(looksLikeText([0xFF, 0xFE, 65, 0]), isTrue);
    expect(looksLikeText(utf8.encode('日本語\r\n\ttext')), isTrue);
    expect(looksLikeText([0x93, 0xFA, 0x96, 0x7B]), isTrue); // Shift-JIS
    expect(looksLikeText([1, 2, 3, 65, 66]), isFalse);
    expect(looksLikeText([]), isFalse);
  });
}
