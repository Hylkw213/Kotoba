import 'dart:async';
import 'dart:io';

import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:kotoba_companion/platform.dart';
import 'package:kotoba_companion/player/logic/phone_clock.dart';
import 'package:kotoba_companion/player/logic/sync_decision.dart';
import 'package:kotoba_companion/player/logic/timeline_map.dart';
import 'package:kotoba_companion/player/player_store.dart';
import 'package:kotoba_companion/protocol/kotoba_api.dart';
import 'package:kotoba_companion/protocol/models.dart';
import 'package:kotoba_companion/state/app_state.dart';
import 'package:kotoba_companion/state/download_manager.dart';
import 'package:kotoba_companion/state/upload_manager.dart';
import 'package:kotoba_companion/storage/stores.dart';
import 'package:shared_preferences/shared_preferences.dart';

class UploadFakeApi extends KotobaApi {
  UploadFakeApi({this.docs = const [], this.onUpload}) : super();
  List<DocSummary> docs;
  Future<void> Function(String name)? onUpload;
  final uploaded = <String>[];
  final sentAs = <(String?, bool)>[];
  int listCalls = 0;

  @override
  Future<List<DocSummary>> listDocs() async {
    listCalls++;
    return docs;
  }

  @override
  Future<DocSummary> uploadDocument(
    File file, {
    String? filename,
    String? mime,
    bool reuse = false,
    ProgressCallback? onProgress,
    CancelToken? cancel,
    Duration stall = kStallTimeout,
    Duration responseTimeout = const Duration(seconds: 60),
  }) async {
    uploaded.add(filename ?? '');
    sentAs.add((mime, reuse));
    await onUpload?.call(filename ?? '');
    return const DocSummary(
      id: 'n',
      title: 't',
      filename: 'f',
      format: 'pdf',
      status: 'extracting',
      hasCover: false,
    );
  }
}

class CountingKeepAlive implements KeepAlive {
  int begins = 0, ends = 0;
  @override
  Future<void> begin(String text) async => begins++;
  @override
  Future<void> update(String text) async {}
  @override
  Future<void> end() async => ends++;
}

Future<(AppState, UploadManager, UploadQueue, Directory)> uploadRig(
  KotobaApi? api, {
  CountingKeepAlive? ka,
}) async {
  SharedPreferences.setMockInitialValues({});
  final prefs = await SharedPreferences.getInstance();
  final tmp = Directory.systemTemp.createTempSync('kotoba-up');
  addTearDown(() => tmp.deleteSync(recursive: true));
  final app = AppState(
    desktopStore: DesktopStore(prefs),
    credentialStore: MemoryCredentialStore(),
  );
  app.desktop = const DesktopRecord(id: 'd', name: 'PC', fp: 'ab');
  app.credentials = const Credentials('a', 'b');
  app.status = ConnStatus.connected;
  app.api = api;
  final q = UploadQueue(prefs);
  final um = UploadManager(queue: q, app: app, stagingDir: tmp, keepAlive: ka);
  return (app, um, q, tmp);
}

void main() {
  group('timeline sentence ids (M6)', () {
    final m = TimelineMap(
      const Timeline(
        exportId: 'e',
        docId: 'd',
        durationMs: 9000,
        chapters: [],
        segments: [
          TimelineSegment(
            'c1',
            's1',
            1000,
            4000,
            sentenceIds: ['s1', 's2', 's3'],
          ),
          TimelineSegment('c2', 's4', 5000, 9000),
        ],
      ),
    );
    test('any sentence in the chunk maps to its segment', () {
      expect(m.msForSentence('s1', 0), 1000);
      expect(m.msForSentence('s3', 0), 1000);
      expect(m.msForSentence('s3', 1.5), 2500);
      expect(m.msForSentence('s4', 0), 5000); // old desktop: only sentence_id
      expect(m.msForSentence('nope', 0), isNull);
    });
    test('Timeline.fromJson reads sentence_ids, tolerates their absence', () {
      final t = Timeline.fromJson({
        'segments': [
          {
            'chunk_id': 'c',
            'sentence_id': 'a',
            'sentence_ids': ['a', 'b'],
            'start_ms': 0,
            'end_ms': 5,
          },
          {'chunk_id': 'd', 'sentence_id': 'x', 'start_ms': 5, 'end_ms': 9},
        ],
      });
      expect(t.segments[0].sentenceIds, ['a', 'b']);
      expect(t.segments[1].sentenceIds, isEmpty);
    });
  });

  test(
    'a transfer over before Android was answered leaves no service',
    () async {
      TestWidgetsFlutterBinding.ensureInitialized();
      const channel = MethodChannel('flutter_foreground_task/methods');
      final messenger =
          TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger;
      final answer = Completer<int>();
      final calls = <String>[];
      var running = false;
      messenger.setMockMethodCallHandler(channel, (call) async {
        calls.add(call.method);
        switch (call.method) {
          case 'checkNotificationPermission':
            return 1; // denied: it is asked for
          case 'requestNotificationPermission':
            return answer.future;
          case 'isRunningService':
            return running;
          case 'startService':
            running = true;
          case 'stopService':
            running = false;
        }
        return null;
      });
      addTearDown(() => messenger.setMockMethodCallHandler(channel, null));
      final k = ForegroundKeepAlive();
      final begun = k.begin('Downloading');
      await pumpEventQueue();
      expect(calls, contains('requestNotificationPermission'));
      final ended = k.end();
      await pumpEventQueue();
      answer.complete(0);
      await begun;
      await ended;
      await pumpEventQueue();
      expect(running, isFalse);
    },
  );

  test('M7: ForegroundKeepAlive is ref-counted', () async {
    final k = ForegroundKeepAlive();
    final before = ForegroundKeepAlive.users;
    await k.begin('a');
    await k.begin('b');
    expect(ForegroundKeepAlive.users, before + 2);
    await k.end();
    expect(
      ForegroundKeepAlive.users,
      before + 1,
    ); // still held: service not stopped
    await k.end();
    expect(ForegroundKeepAlive.users, before);
  });

  test('L8: safeName rejects dot-only names', () {
    expect(DownloadManager.safeName('..'), 'audiobook');
    expect(DownloadManager.safeName('...'), 'audiobook');
    expect(DownloadManager.safeName(' . '), 'audiobook');
    expect(DownloadManager.safeName('../x'), '.._x');
    expect(DownloadManager.safeName('Book.m4b'), 'Book.m4b');
  });

  test('L6: magic bytes', () {
    expect(hasBookMagic('%PDF-1.7'.codeUnits, BookFormat.pdf), isTrue);
    expect(hasBookMagic([0x50, 0x4B, 0x03, 0x04, 0], BookFormat.epub), isTrue);
    expect(hasBookMagic('%PDF-1.7'.codeUnits, BookFormat.epub), isFalse);
    expect(hasBookMagic([0x50, 0x4B, 0x03, 0x04, 0], BookFormat.pdf), isFalse);
    expect(hasBookMagic([1, 2], BookFormat.pdf), isFalse);
    final mobi = [...List.filled(60, 0), ...'BOOKMOBI'.codeUnits];
    expect(mobi.length, kBookMagicBytes);
    expect(hasBookMagic(mobi, BookFormat.mobi), isTrue);
    expect(hasBookMagic(mobi, BookFormat.pdf), isFalse);
    expect(hasBookMagic(mobi.sublist(0, 64), BookFormat.mobi), isFalse);
    expect(bookFormat('Book.MOBI'), BookFormat.mobi);
    expect(bookFormat('Book', 'application/epub+zip'), BookFormat.epub);
    expect(bookFormat('notes.txt'), BookFormat.txt);
    expect(bookFormat('README.markdown'), BookFormat.md);
    expect(bookFormat('README', 'text/x-markdown'), BookFormat.md);
    expect(bookFormat('old.doc', 'application/msword'), isNull);
    expect(bookFormat('photo.jpg', 'image/jpeg'), isNull);
  });

  group('uploads', () {
    test(
      'L6: enqueue rejects a file whose bytes do not match its name',
      () async {
        final (_, um, q, tmp) = await uploadRig(null);
        final bad = File('${tmp.path}/evil.pdf')
          ..writeAsBytesSync('not a pdf'.codeUnits);
        final good = File('${tmp.path}/ok.pdf')
          ..writeAsBytesSync('%PDF-1.4 hi'.codeUnits);
        expect(await um.enqueue(bad.path), contains('damaged'));
        expect(await um.enqueue(good.path), isNull);
        expect(q.items, hasLength(1));
      },
    );

    test(
      'L1: an item that was uploading is not re-sent if the desktop already has it',
      () async {
        final api = UploadFakeApi();
        final (app, um, q, tmp) = await uploadRig(api);
        final f = File('${tmp.path}/b.pdf')
          ..writeAsBytesSync('%PDF-1'.codeUnits);
        final item = await q.add(f.path, 'b.pdf');
        item.firstAttemptAt = DateTime.now().subtract(
          const Duration(minutes: 1),
        );
        api.docs = [
          DocSummary(
            id: 'x',
            title: 'b',
            filename: 'b.pdf',
            format: 'pdf',
            status: 'ready',
            hasCover: false,
            createdAt: DateTime.now().toUtc().toIso8601String(),
          ),
        ];
        await um.flush();
        expect(item.status, UploadStatus.done);
        expect(api.uploaded, isEmpty);
        expect(app.isConnected, isTrue);
      },
    );

    test(
      'L1: no matching doc (or one created before the attempt) -> uploads',
      () async {
        final api = UploadFakeApi();
        final (_, um, q, tmp) = await uploadRig(api);
        final f = File('${tmp.path}/b.pdf')
          ..writeAsBytesSync('%PDF-1'.codeUnits);
        final item = await q.add(f.path, 'b.pdf');
        item.firstAttemptAt = DateTime.now();
        api.docs = [
          DocSummary(
            id: 'x',
            title: 'b',
            filename: 'b.pdf',
            format: 'pdf',
            status: 'ready',
            hasCover: false,
            createdAt: DateTime.now()
                .toUtc()
                .subtract(const Duration(days: 3))
                .toIso8601String(),
          ),
        ];
        await um.flush();
        expect(item.status, UploadStatus.done);
        expect(api.uploaded, ['b.pdf']);
      },
    );

    test(
      'a first attempt does not check the doc list and persists firstAttemptAt',
      () async {
        final api = UploadFakeApi();
        final (_, um, q, tmp) = await uploadRig(api);
        final f = File('${tmp.path}/b.pdf')
          ..writeAsBytesSync('%PDF-1'.codeUnits);
        final item = await q.add(f.path, 'b.pdf');
        await um.flush();
        expect(api.listCalls, 0);
        expect(item.firstAttemptAt, isNotNull);
        expect(UploadItem.fromJson(item.toJson()).firstAttemptAt, isNotNull);
      },
    );

    test(
      'L2: an item queued while flush is finishing is not stranded',
      () async {
        final ka = CountingKeepAlive();
        final api = UploadFakeApi();
        final (_, um, q, tmp) = await uploadRig(api, ka: ka);
        final f1 = File('${tmp.path}/1.pdf')
          ..writeAsBytesSync('%PDF-1'.codeUnits);
        final f2 = File('${tmp.path}/2.pdf')
          ..writeAsBytesSync('%PDF-1'.codeUnits);
        await q.add(f1.path, '1.pdf');
        // While the first upload runs, a second item arrives and its own
        // flush() bounces off `_busy`.
        api.onUpload = (name) async {
          if (name == '1.pdf') {
            await q.add(f2.path, '2.pdf');
            unawaited(um.flush());
          }
        };
        await um.flush();
        expect(api.uploaded, ['1.pdf', '2.pdf']);
        expect(q.items.every((i) => i.status == UploadStatus.done), isTrue);
        expect(ka.begins, ka.ends);
      },
    );
  });

  group('app state', () {
    test(
      'L4: a 401 from a normal request flips a connected app to revoked',
      () async {
        final (app, _, _, _) = await uploadRig(UploadFakeApi());
        app.noteTransportError(ApiException(401, 'x'));
        expect(app.status, ConnStatus.revoked);
      },
    );
  });

  group('PositionSyncer 401 (L4)', () {
    test('stops retrying, keeps pending, reports; reset clears it', () async {
      SharedPreferences.setMockInitialValues({});
      final store = PlayerStore(await SharedPreferences.getInstance());
      var puts = 0;
      final errors = <Object>[];
      final api = _PutApi(() {
        puts++;
        throw ApiException(401, 'no');
      });
      final s = PositionSyncer(
        store: store,
        api: () => api,
        onTransportError: errors.add,
      );
      await s.push(
        const PendingPosition(docId: 'a', sentenceId: 's', offsetS: 1, atMs: 1),
      );
      await store.savePending(
        const PendingPosition(docId: 'b', sentenceId: 's', offsetS: 1, atMs: 1),
      );
      await s.flush();
      expect(
        puts,
        2,
      ); // one per flush; the second doc is never tried after a 401
      expect(errors, hasLength(2));
      expect(errors.first, isA<ApiException>());
      expect(store.pending(), hasLength(2));
      await store.clearAllPending();
      expect(store.pending(), isEmpty);
    });
  });

  test('the place of a book the phone still has waits while the computer has '
      'it in its Trash', () async {
    SharedPreferences.setMockInitialValues({});
    final store = PlayerStore(await SharedPreferences.getInstance());
    var gone = true, onPhone = true;
    final sent = <String>[];
    final api = _PutApi(() {
      if (gone) throw ApiException(404, 'no such doc');
      sent.add('put');
    });
    final s = PositionSyncer(
      store: store,
      api: () => api,
      onPhone: (id) => id == 'a' && onPhone,
    );
    final at = phoneNow().millisecondsSinceEpoch;
    PendingPosition place(String id) =>
        PendingPosition(docId: id, sentenceId: 's', offsetS: 1, atMs: at);
    await store.savePending(place('a'));
    await store.savePending(place('b')); // not on the phone
    await s.flush();
    expect(store.pending().single.docId, 'a');
    gone = false; // restored
    await s.flush();
    expect(sent, hasLength(1));
    expect(store.pending(), isEmpty);

    // Removed from the phone as well: nothing is left to keep it for.
    gone = true;
    onPhone = false;
    await s.push(place('a'));
    expect(store.pending(), isEmpty);
    s.dispose();
  });

  group('PositionSyncer newer wins', () {
    final now = DateTime.utc(2026, 11, 14, 12);
    final lastNight = now.subtract(const Duration(hours: 14));
    final old = PendingPosition(
      docId: 'a',
      sentenceId: 'b233:s0',
      offsetS: 10,
      atMs: lastNight.millisecondsSinceEpoch,
    );

    /// Flushes [old] against a desktop last active at [desktopActive];
    /// returns how many puts happened and whether pending is left.
    Future<(int, bool)> run(String desktopActive) async {
      SharedPreferences.setMockInitialValues({});
      final store = PlayerStore(await SharedPreferences.getInstance());
      var puts = 0;
      final api = _PutApi(() => puts++)..lastActiveAt = desktopActive;
      final s = PositionSyncer(store: store, api: () => api, now: () => now);
      await store.savePending(old);
      await s.flush();
      return (puts, store.pending().isNotEmpty);
    }

    test('old pending older than the desktop activity is dropped', () async {
      expect(await run('2026-11-14T08:00:00Z'), (0, false));
    });

    test('old pending newer than the desktop activity is pushed', () async {
      expect(await run('2026-11-13T01:00:00Z'), (1, false));
    });

    test('a late push says how old the place is', () async {
      SharedPreferences.setMockInitialValues({});
      final store = PlayerStore(await SharedPreferences.getInstance());
      final api = _PutApi(() {});
      final s = PositionSyncer(store: store, api: () => api, now: () => now);
      await store.savePending(old);
      await s.flush();
      expect(
        api.lastAge!.inMilliseconds,
        now.millisecondsSinceEpoch - old.atMs,
      );
    });

    test('a request on a connection that died is given up once there is a new '
        'one', () async {
      SharedPreferences.setMockInitialValues({});
      final store = PlayerStore(await SharedPreferences.getInstance());
      final api = _HangingApi();
      final s = PositionSyncer(store: store, api: () => api);
      PendingPosition at(String sentence) => PendingPosition(
        docId: 'a',
        sentenceId: sentence,
        offsetS: 1,
        atMs: DateTime.now().millisecondsSinceEpoch,
      );
      final first = s.push(at('s1')); // never answered
      await pumpEventQueue();
      final second = s.push(at('s2')); // waits for it
      await pumpEventQueue();
      expect(api.sent, ['s1']);
      await s.flush(reconnected: true);
      await (first, second).wait;
      expect(api.sent, ['s1', 's2']);
      expect(store.pending(), isEmpty);
    });

    test('a place the desktop could not save is tried again by itself', () async {
      SharedPreferences.setMockInitialValues({});
      final store = PlayerStore(await SharedPreferences.getInstance());
      var puts = 0;
      final api = _PutApi(() {
        if (++puts < 3) throw ApiException(502, 'the api restarts');
      });
      final s = PositionSyncer(
        store: store,
        api: () => api,
        retryMin: const Duration(milliseconds: 5),
        now: () => now,
      );
      addTearDown(s.dispose);
      await s.push(
        PendingPosition(
          docId: 'a',
          sentenceId: 's',
          offsetS: 1,
          atMs: now.millisecondsSinceEpoch,
        ),
      );
      expect(store.pending(), hasLength(1));
      await Future<void>.delayed(const Duration(milliseconds: 100));
      expect(puts, 3);
      expect(store.pending(), isEmpty);
    });

    test('the connection is held while a place is sent', () async {
      SharedPreferences.setMockInitialValues({});
      final store = PlayerStore(await SharedPreferences.getInstance());
      var holds = 0, heldAtPut = 0;
      final api = _PutApi(() => heldAtPut = holds);
      final s = PositionSyncer(
        store: store,
        api: () => api,
        hold: () {
          holds++;
          return () => holds--;
        },
        now: () => now,
      );
      final sent = s.push(
        PendingPosition(
          docId: 'a',
          sentenceId: 's',
          offsetS: 1,
          atMs: now.millisecondsSinceEpoch,
        ),
      );
      expect(holds, 1); // at once: the app is being left
      await sent;
      expect(heldAtPut, 1);
      expect(holds, 0);
    });

    test('desktop time without a zone is read as UTC', () {
      expect(
        shouldPushPending(
          localAtMs: DateTime.utc(2026, 11, 14, 8, 0, 1).millisecondsSinceEpoch,
          desktopActiveAt: parseDesktopTime('2026-11-14T08:00:00'),
        ),
        isTrue,
      );
      expect(
        shouldPushPending(
          localAtMs: DateTime.utc(2026, 11, 14, 7).millisecondsSinceEpoch,
          desktopActiveAt: parseDesktopTime('2026-11-14T08:00:00'),
        ),
        isFalse,
      );
      expect(shouldPushPending(localAtMs: 1, desktopActiveAt: null), isTrue);
    });
  });
}

class _PutApi extends KotobaApi {
  _PutApi(this.onPut) : super();
  final void Function() onPut;
  String? lastActiveAt;
  Duration? lastAge;
  @override
  Future<DocSummary> getDoc(String id) async => DocSummary(
    id: id,
    title: 't',
    filename: 'f',
    format: 'epub',
    status: 'ready',
    hasCover: false,
    lastActiveAt: lastActiveAt,
  );
  @override
  Future<void> putPosition(
    String docId,
    String sentenceId,
    double offsetS, {
    Duration Function()? age,
    int? atMs,
    CancelToken? cancel,
  }) async {
    lastAge = age?.call();
    onPut();
  }
}

/// Never answers the first place.
class _HangingApi extends KotobaApi {
  final sent = <String>[];
  @override
  Future<void> putPosition(
    String docId,
    String sentenceId,
    double offsetS, {
    Duration Function()? age,
    int? atMs,
    CancelToken? cancel,
  }) {
    sent.add(sentenceId);
    return sent.length == 1 ? Completer<void>().future : Future.value();
  }
}
