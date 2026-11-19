import 'dart:convert';
import 'dart:io';

import 'package:flutter_test/flutter_test.dart';
import 'package:kotoba_companion/player/mini_player.dart';
import 'package:kotoba_companion/protocol/models.dart';
import 'package:kotoba_companion/state/app_state.dart';
import 'package:kotoba_companion/state/download_manager.dart';
import 'package:kotoba_companion/state/inbox_manager.dart';
import 'package:kotoba_companion/storage/download.dart';
import 'package:kotoba_companion/storage/stores.dart';
import 'package:shared_preferences/shared_preferences.dart';

DocSummary doc({double? progress, String? sentence}) => DocSummary(
  id: 'd',
  title: 'Sapiens',
  filename: '',
  format: 'epub',
  status: 'ready',
  hasCover: false,
  readingProgress: progress,
  positionSentenceId: sentence,
);

InboxItem item(String id, String export, String doc, String? fmt) =>
    InboxItem(id: id, exportId: export, docId: doc, title: 't', format: fmt);

void main() {
  group('mini player subtitle', () {
    String sub({
      int pos = 0,
      bool loading = false,
      bool stream = true,
      DocSummary? d,
    }) => miniSubtitle(
      positionMs: pos,
      playing: false,
      loading: loading,
      isStream: stream,
      map: null,
      doc: d,
    );

    test('waiting to connect with progress shows Connecting and the %', () {
      expect(
        sub(loading: true, d: doc(progress: 0.02)),
        'Connecting… · 2% read',
      );
    });
    test('connecting with no known progress is just Connecting', () {
      expect(sub(loading: true), 'Connecting…');
    });
    test('never "Not started" for a book with progress', () {
      expect(sub(d: doc(progress: 0.02)), '2% read');
      expect(sub(d: doc(sentence: 'b1:s0')), 'In progress');
      expect(sub(d: doc()), 'Not started');
    });
    test('a real position wins', () {
      expect(sub(pos: 65000, d: doc(progress: 0.5)), 'Paused · 1:05');
    });
  });

  group('inbox format choice', () {
    test('M4B is handled before MP3 when both arrive together', () {
      final out = orderInboxItems([
        item('1', 'e1', 'd', 'mp3'),
        item('2', 'e2', 'd', 'm4b'),
        item('3', 'e3', 'x', 'mp3'),
      ]);
      expect([for (final i in out) i.id], ['2', '1', '3']);
    });
  });
  group('inbox skips a second format of a book already on the phone', () {
    late Directory tmp;
    late DownloadManager dm;

    Future<void> setUpDm({bool haveM4b = false}) async {
      tmp = Directory.systemTemp.createTempSync('kotoba-fmt');
      addTearDown(() => tmp.deleteSync(recursive: true));
      final seed = <Map<String, dynamic>>[];
      if (haveM4b) {
        final f = File('${tmp.path}/a.m4b')..writeAsBytesSync([1]);
        seed.add(
          Download(
            exportId: 'e2',
            docId: 'd',
            docTitle: 'Sapiens',
            format: 'm4b',
            filename: 'a.m4b',
            path: f.path,
            sizeBytes: 1,
            downloadedAt: DateTime(2026),
          ).toJson(),
        );
      }
      SharedPreferences.setMockInitialValues({
        'download_index': jsonEncode(seed),
      });
      final app = AppState(
        desktopStore: DesktopStore(await SharedPreferences.getInstance()),
        credentialStore: MemoryCredentialStore(),
      );
      addTearDown(app.dispose);
      dm = DownloadManager(
        prefs: await SharedPreferences.getInstance(),
        baseDir: tmp,
        app: app,
      );
      addTearDown(dm.dispose);
    }

    test('already downloaded as M4B: the MP3 is not auto-downloaded', () async {
      await setUpDm(haveM4b: true);
      expect(shouldAutoDownload(item('1', 'e1', 'd', 'mp3'), dm), isFalse);
      // another book is unaffected, and the same export counts as handled
      expect(shouldAutoDownload(item('3', 'e3', 'other', 'mp3'), dm), isTrue);
      expect(shouldAutoDownload(item('2', 'e2', 'd', 'm4b'), dm), isTrue);
    });

    test('other format still downloading blocks it too', () async {
      await setUpDm();
      expect(shouldAutoDownload(item('1', 'e1', 'd', 'mp3'), dm), isTrue);
      dm.active['e2'] = ActiveDownload('e2', 'd', 'Sapiens', 'm4b');
      expect(shouldAutoDownload(item('1', 'e1', 'd', 'mp3'), dm), isFalse);
    });
  });
}
