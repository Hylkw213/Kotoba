// download_chaos_test.dart with a computer that keeps changing the book:
// its text, its voice, the parts it leaves out. The app is killed at any
// moment (what is on the disk right then is what the next start finds), any
// write can find the phone full, and any one request can fail. In the end
// the book has to be exactly what the computer has, and a book that was
// whole must have stayed whole all the way.
//   flutter test test_chaos/book_changes_chaos_test.dart  (CHAOS_SEED / CHAOS_SEEDS)

import 'dart:convert';
import 'dart:io';
import 'dart:math';
import 'dart:typed_data';

import 'package:flutter_test/flutter_test.dart';
import 'package:kotoba_companion/protocol/book_text.dart';
import 'package:kotoba_companion/protocol/models.dart';
import 'package:kotoba_companion/protocol/stream_source.dart';
import 'package:kotoba_companion/protocol/text_models.dart';
import 'package:kotoba_companion/state/chunk_downloader.dart';
import 'package:kotoba_companion/storage/chunk_store.dart';

import '../test/chunk_download_test.dart' show FakeDesktop, ch;

/// The sound of a part: its voice and text.
String sound(String voice, StreamChunk c) => '$voice/${c.textHash}';

class ChangingDesktop extends FakeDesktop {
  ChangingDesktop(super.chunks, this.rng) : super();
  final Random rng;
  double failing = 0;

  Future<void> _net() async {
    await Future<void>.delayed(Duration(milliseconds: rng.nextInt(4)));
    if (down) throw const SocketException('down');
    if (rng.nextDouble() < failing) {
      throw rng.nextBool()
          ? ApiException(502, 'away')
          : const SocketException('reset');
    }
  }

  @override
  Future<DocSummary> getDoc(String docId) async {
    await _net();
    return super.getDoc(docId);
  }

  @override
  Future<List<StreamChunk>> getChunks(
    String docId, {
    void Function(List<TextChunk> chunks)? onText,
  }) async {
    await _net();
    onText?.call(_text());
    return [...chunks];
  }

  List<TextChunk> _text() => [
    for (final c in chunks)
      TextChunk(id: c.id, index: c.index, text: '${c.textHash}'),
  ];

  @override
  Future<List<TextChunk>> getTextChunks(String docId) async {
    await _net();
    return _text();
  }

  @override
  Future<BookText> getBookText(String docId) async {
    await _net();
    return BookText.fromJson({
      'chapters': [
        {'id': 'c0', 'title': 'One'},
      ],
      'images': [
        {'name': 'v$textVersion.png'},
      ],
    });
  }

  @override
  Future<Uint8List?> docImage(String docId, String name) async {
    await _net();
    return Uint8List.fromList([1, 2, 3]);
  }

  @override
  Future<Uint8List?> chunkAudio(String d, String id, String e, String v) async {
    await _net();
    final i = chunks.indexWhere((c) => c.id == id);
    if (i < 0 || !ready.contains(i)) return null;
    fetched.add(id);
    return utf8.encode(sound(v, chunks[i]));
  }
}

/// Any write can find the phone full.
class FullStore extends ChunkStore {
  FullStore(super.root, this.full) : super(flush: () async {});
  final bool Function() full;
  void _room() {
    if (full()) {
      throw const FileSystemException(
        'writeFrom failed',
        '/data/x.tmp',
        OSError('No space left on device', 28),
      );
    }
  }

  @override
  Future<int> saveChunk(
    String docId,
    String chunkId, {
    required Uint8List opus,
    required double? durationS,
    List<ChunkWord>? words,
  }) async {
    _room();
    return super.saveChunk(
      docId,
      chunkId,
      opus: opus,
      durationS: durationS,
      words: words,
    );
  }

  @override
  Future<void> writeManifest(BookManifest m, {String? folder}) async {
    _room();
    return super.writeManifest(m, folder: folder);
  }

  @override
  Future<void> writeSizeCache(String docId, int bytes, int parts) async {
    _room();
    return super.writeSizeCache(docId, bytes, parts);
  }

  @override
  Future<int> saveImage(String docId, String name, Uint8List bytes) async {
    _room();
    return super.saveImage(docId, name, bytes);
  }
}

/// The disk as it is right now, in a folder of its own.
Directory snapshot(Directory from) {
  final to = Directory.systemTemp.createTempSync('kotoba_changes');
  for (final e in from.listSync(recursive: true)) {
    final path = '${to.path}${e.path.substring(from.path.length)}';
    try {
      if (e is Directory) Directory(path).createSync(recursive: true);
      if (e is File) {
        File(path).parent.createSync(recursive: true);
        e.copySync(path);
      }
    } catch (_) {} // renamed just now
  }
  return to;
}

void main() {
  final env = Platform.environment;
  final base = int.tryParse(env['CHAOS_SEED'] ?? '') ?? 1;
  final n = int.tryParse(env['CHAOS_SEEDS'] ?? '') ?? 30;

  for (var seed = base; seed < base + n; seed++) {
    test('a book that keeps changing, seed $seed', () async {
      final rng = Random(seed);
      var tmp = Directory.systemTemp.createTempSync('kotoba_changes');
      final dirs = [tmp];
      var full = false;
      var store = FullStore(tmp, () => full);
      const parts = 12;
      final d = ChangingDesktop([
        for (var i = 0; i < parts; i++) ch(i, hash: 'a$i'),
      ], rng)..textVersion = 1;
      d.bundles = rng.nextBool();
      if (rng.nextBool()) d.ready.addAll(List.generate(parts, (i) => i));
      final log = <String>[];
      final bad = <String>[];

      BookDownloader make(int? textVersion) => BookDownloader(
        docId: 'doc1',
        title: 'Book',
        store: store,
        api: () => d.down ? null : d,
        poll: const Duration(milliseconds: 10),
        pollMax: const Duration(milliseconds: 40),
        retry: const Duration(milliseconds: 10),
        storageRetry: const Duration(milliseconds: 15),
        persistEvery: Duration(milliseconds: rng.nextInt(60)),
        batch: 1 + rng.nextInt(4),
        relook: const Duration(milliseconds: 30),
        textVersion: textVersion,
      );
      var b = make(null)..start();
      var whole = false;
      void Function()? release;
      // The player with the book open: what it reads from the phone is
      // always the part it asked for.
      LocalFirstChunkSource? player;
      var playing = const <StreamChunk>[];
      final heard = <String, int>{};

      Future<void> look() async {
        final doc = DocSummary(
          id: 'doc1',
          title: 'Book',
          filename: 'b.epub',
          format: 'epub',
          status: 'ready',
          hasCover: false,
          engineId: 'kokoro',
          voiceId: d.voice,
          textVersion: d.textVersion,
          skips: d.skips,
        );
        if (!await b.voiceOnComputer('kokoro', d.voice) &&
            !await b.textOnComputer(doc)) {
          await b.fetchMissingText(doc);
        }
      }

      var hash = 0;
      bool left(int i) => d.skips.isNotEmpty && i % 5 == 4;
      StreamChunk part(int i) => ch(i, skipped: left(i), hash: 'n${hash++}');
      for (var step = 0; step < 90; step++) {
        await Future<void>.delayed(Duration(milliseconds: rng.nextInt(20)));
        switch (rng.nextInt(16)) {
          case 0:
            d.down = !d.down;
            log.add('down=${d.down}');
            b.connectionChanged();
          case 1:
            d.failing = [0.0, 0.0, 0.1, 0.4][rng.nextInt(4)];
            log.add('failing=${d.failing}');
          case 2:
            full = !full;
            log.add('full=$full');
          case 3 || 4:
            final i = rng.nextInt(d.chunks.length);
            log.add('text $i');
            d.chunks[i] = part(i);
            d.textVersion = d.textVersion! + 1;
            d.ready.remove(i);
          case 5:
            // Longer or shorter: from there on every part is another one.
            final len = 8 + rng.nextInt(8);
            log.add('text of $len parts');
            d.chunks.length = min(len, d.chunks.length);
            for (var i = d.chunks.length; i < len; i++) {
              d.chunks.add(part(i));
            }
            d.textVersion = d.textVersion! + 1;
            d.ready.removeWhere((i) => i >= parts || rng.nextInt(4) == 0);
          case 6 || 7:
            d.voice = const ['af', 'bf', 'cf'][rng.nextInt(3)];
            log.add('voice=${d.voice}');
            d.ready.removeWhere((_) => rng.nextBool());
          case 8:
            final on = rng.nextBool();
            log.add('skip=$on');
            d.skips = on ? 'skip_references' : '';
            for (var i = 0; i < d.chunks.length; i++) {
              final c = d.chunks[i];
              d.chunks[i] = ch(i, skipped: left(i), hash: c.textHash);
            }
            whole = false; // changed in place
          case 9:
            log.add('pause');
            b.pause();
          case 10:
            log.add('resume');
            b.resume();
          case 11 || 12:
            log.add('killed');
            tmp = snapshot(tmp);
            dirs.add(tmp);
            final old = b;
            store = FullStore(tmp, () => full);
            release = player = null;
            b = make(old.textVersion);
            old.dispose();
            rng.nextBool() ? await b.restorePaused() : b.start();
            if (rng.nextBool()) b.resume();
          case 13:
            log.add(release == null ? 'opened' : 'closed');
            if (release == null) {
              release = store.hold('doc1');
              final src = LocalFirstChunkSource(store: store, docId: 'doc1');
              try {
                playing = (await src.open()).chunks;
                player = src;
              } on StreamOffline {
                log.add('(nothing saved yet)');
              }
            } else {
              release();
              release = player = null;
            }
          default:
            d.ready.addAll([
              for (var i = 0; i < d.chunks.length; i++)
                if (rng.nextBool()) i,
            ]);
        }
        if (rng.nextInt(3) == 0) await look();
        final src = player;
        if (src != null && src.voice != null) {
          final v = src.voice!.split('/').last;
          for (final c in playing) {
            try {
              final a = utf8.decode((await src.chunkAudio(c.id))!);
              if (a == sound(v, c)) continue;
              // One that came in just as the text changed is replaced at the
              // next look; it may not stay.
              final n = heard['$step ${c.id}'] =
                  (heard['${step - 1} ${c.id}'] ?? 0) + 1;
              if (n == 8) bad.add('step $step: plays $a for ${sound(v, c)}');
            } on ChunkNotSaved {
              continue;
            }
          }
        }
        final m = await store.manifest('doc1');
        final have = await store.savedIds('doc1');
        final all =
            m != null &&
            m.playable.isNotEmpty &&
            m.playable.every((c) => have.contains(c.id));
        // (Read while two folders were being swapped: looked at again.)
        if (whole && !all && m != null) {
          final again = await store.manifest('doc1');
          final now = await store.savedIds('doc1');
          final gone = again?.playable.where((c) => !now.contains(c.id));
          if (again == null || gone!.isNotEmpty) {
            bad.add('step $step (${log.last}): not whole any more');
          }
          whole = false;
        }
        if (all && b.isComplete && !b.newVoiceReady) whole = true;
      }

      release?.call();
      d
        ..down = false
        ..failing = 0
        ..ready.addAll(List.generate(d.chunks.length, (i) => i));
      full = false;
      b.resume();
      b.connectionChanged();
      final v = d.voice, end = DateTime.now().add(const Duration(seconds: 6));
      Future<List<String>> wrong() async {
        if (!b.isComplete) return ['${b.status} ${b.progress.saved}'];
        final out = <String>[];
        final m = await store.manifest('doc1');
        if (m == null) return ['no chunk list'];
        if (m.voiceId != v) out.add('voice ${m.voiceId}');
        if (m.chunks.length != d.chunks.length) out.add('another list');
        final play = d.chunks.where((c) => !c.skipped).length;
        if (b.progress.saved != play || b.progress.total != play) {
          out.add('shows ${b.progress.saved}/${b.progress.total} of $play');
        }
        for (final c in d.chunks) {
          final a = await store.readOpus('doc1', c.id);
          if (a == null && c.skipped) continue;
          final s = a == null ? 'nothing' : utf8.decode(a);
          if (s != sound(v, c)) out.add('${c.id} is $s, not ${sound(v, c)}');
        }
        try {
          final text = [
            for (final t
                in jsonDecode(
                      File(store.textChunksPath('doc1')).readAsStringSync(),
                    )
                    as List)
              (t as Map)['text'],
          ];
          if ('$text' != '${[for (final c in d.chunks) c.textHash]}') {
            out.add('text $text');
          }
        } catch (e) {
          out.add('no text');
        }
        if (!store.hasImage('doc1', 'v${d.textVersion}.png')) {
          out.add('no picture v${d.textVersion}');
        }
        final left = [
          for (final e in Directory('${tmp.path}/chunks').listSync())
            if (!e.path.endsWith('/doc1')) e.path.split('/').last,
          for (final e in store.bookDir('doc1').listSync(recursive: true))
            if (e.path.endsWith('.tmp')) e.path.split('/').last,
        ];
        if (left.isNotEmpty) out.add('left over $left');
        return out;
      }

      var w = await wrong();
      while (w.isNotEmpty && DateTime.now().isBefore(end)) {
        await Future<void>.delayed(const Duration(milliseconds: 20));
        await look();
        w = await wrong();
      }
      bad.addAll(w);
      await b.stop();
      b.dispose();
      expect(bad, isEmpty, reason: 'seed $seed: ${log.join(', ')}');
      await Future<void>.delayed(const Duration(milliseconds: 50));
      for (final t in dirs) {
        try {
          t.deleteSync(recursive: true);
        } catch (_) {}
      }
    });
  }
}
