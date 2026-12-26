// #215: a book opened again while it is still loaded (its player screen was
// closed, the book kept in the mini player) didn't ask about the computer's
// newer place: PlayerHost handed back the loaded controller, and only a
// fresh load asked.
import 'dart:convert';
import 'dart:io';

import 'package:flutter_test/flutter_test.dart';
import 'package:kotoba_companion/player/player_host.dart';
import 'package:kotoba_companion/player/player_store.dart';
import 'package:kotoba_companion/protocol/kotoba_api.dart';
import 'package:kotoba_companion/protocol/models.dart';
import 'package:kotoba_companion/state/app_state.dart';
import 'package:kotoba_companion/storage/download.dart';
import 'package:kotoba_companion/storage/stores.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'player_test.dart' show FakeBackend;

/// The computer's view of the book, changed by the test.
class _DocApi extends KotobaApi {
  _DocApi(this.doc) : super();
  DocSummary doc;
  @override
  Future<DocSummary> getDoc(String id) async => doc;
}

DocSummary _at(String sentence, String activeAt) => DocSummary(
  id: 'doc-a',
  title: 'Book',
  filename: 'a.m4b',
  format: 'm4b',
  status: 'ready',
  hasCover: false,
  positionSentenceId: sentence,
  lastActiveAt: activeAt,
);

void main() {
  test('opening a loaded book again asks when the computer moved on '
      'since the phone saved its place', () async {
    SharedPreferences.setMockInitialValues({});
    final prefs = await SharedPreferences.getInstance();
    final dir = await Directory.systemTemp.createTemp('reopen');
    addTearDown(() => dir.delete(recursive: true));
    // A 100 s book: s1 is its first half, s2 its second.
    final tl = File('${dir.path}/timeline.json');
    await tl.writeAsString(
      jsonEncode({
        'duration_ms': 100000,
        'chapters': [],
        'segments': [
          {
            'chunk_id': 'c1',
            'sentence_id': 's1',
            'start_ms': 0,
            'end_ms': 50000,
          },
          {
            'chunk_id': 'c2',
            'sentence_id': 's2',
            'start_ms': 50000,
            'end_ms': 100000,
          },
        ],
      }),
    );
    final d = Download(
      exportId: 'reopen-a',
      docId: 'doc-a',
      docTitle: 'Book',
      format: 'm4b',
      filename: 'a.m4b',
      path: '${dir.path}/a.m4b',
      sizeBytes: 1,
      downloadedAt: DateTime(2026),
      timelinePath: tl.path,
    );
    // The phone's place: 10 s, saved at 10:00. The computer's: 0 s, at 9:00.
    final store = PlayerStore(prefs);
    await store.savePosition('reopen-a', 10000, DateTime.utc(2026, 12, 22, 10));
    final api = _DocApi(_at('s1', '2026-12-22T09:00:00+00:00'));
    final app = AppState(
      desktopStore: DesktopStore(prefs),
      credentialStore: MemoryCredentialStore(),
    );
    app.status = ConnStatus.connected;
    app.api = api;
    final host = PlayerHost(
      app: app,
      store: store,
      backendFactory: () =>
          FakeBackend()..duration = const Duration(seconds: 100),
    );
    addTearDown(host.close);

    final c = await host.open(d, preview: true);
    expect(c.positionMs, 10000);
    expect(c.choice, isNull); // 10 s apart: nothing to ask

    // Its screen is closed; the book stays loaded. On the computer, the
    // place moves to the second half, after the phone's save.
    api.doc = _at('s2', '2026-12-22T10:05:00+00:00');
    final again = await host.open(d, preview: true);
    expect(again, same(c));
    await pumpEventQueue();
    expect(c.choice, isNotNull);
    expect(c.choice!.desktopNewer, isTrue);
    expect(c.choice!.desktopMs, 50000);
    expect(c.choice!.phoneMs, 10000);
  });
}
