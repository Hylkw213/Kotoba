import 'dart:async';
import 'dart:convert';
import 'dart:io';
import 'dart:isolate';
import 'dart:typed_data';

import 'package:path/path.dart' as p;

import '../protocol/models.dart';
import '../protocol/text_models.dart';
import 'disk_flush.dart';
import 'json_file.dart';

/// One book's chunk list as saved next to its audio, so the book can be
/// opened (and played, as far as it is saved) with no connection at all.
class BookManifest {
  BookManifest({
    required this.docId,
    required this.title,
    required this.engineId,
    required this.voiceId,
    required this.chunks,
    this.startSentenceId,
    this.startChapterId,
    this.skips,
    this.textVersion,
    Map<String, double>? durations,
    DateTime? createdAt,
  }) : durations = durations ?? {},
       createdAt = createdAt ?? DateTime.now();

  final String docId;
  final String title;
  final String engineId;
  final String voiceId;

  /// Every chunk of the book in reading order, skipped ones included.
  final List<StreamChunk> chunks;

  /// The book's start of real content as the desktop reported it when the
  /// book was saved, so an offline, never-played book starts there too.
  final String? startSentenceId;
  final String? startChapterId;

  /// The [DocSummary.skips] the chunks' `skipped` go by; null when saved by
  /// an older app.
  final String? skips;

  /// The [DocSummary.textVersion] the chunks were made from; null when saved
  /// by an older app. The book's text is fetched apart from them, and has a
  /// version of its own.
  final int? textVersion;

  /// Seconds of audio per chunk id, for the chunks saved so far.
  final Map<String, double> durations;
  final DateTime createdAt;
  DocSummary? _doc;

  /// The chunks that are played (not skipped); worked out once.
  late final List<StreamChunk> playable = [
    for (final c in chunks)
      if (!c.skipped) c,
  ];

  /// Durations indexed like [chunks] (null = unknown), the shape the desktop
  /// reports them in.
  List<double?> get durationList => [for (final c in chunks) durations[c.id]];

  /// The book as the player opens it (made once: list rows ask per build).
  DocSummary toDoc() => _doc ??= DocSummary(
    id: docId,
    title: title,
    filename: '',
    format: '',
    status: 'ready',
    hasCover: false,
    engineId: engineId,
    voiceId: voiceId,
    startSentenceId: startSentenceId,
    startChapterId: startChapterId,
  );

  Map<String, dynamic> toJson() => {
    'doc_id': docId,
    'title': title,
    'engine_id': engineId,
    'voice_id': voiceId,
    'start_sentence_id': startSentenceId,
    'start_chapter_id': startChapterId,
    'skips': ?skips,
    'text_version': ?textVersion,
    'created_at': createdAt.toIso8601String(),
    'durations': durations,
    'chunks': [
      for (final c in chunks)
        {
          'id': c.id,
          'index': c.index,
          'sentence_ids': c.sentenceIds,
          'text_length': c.textLength,
          'chapter_id': c.chapterId,
          'skipped': c.skipped,
          'hash': ?c.textHash,
        },
    ],
  };

  factory BookManifest.fromJson(Map<String, dynamic> j) => BookManifest(
    docId: j['doc_id'] as String,
    title: (j['title'] as String?) ?? '',
    engineId: j['engine_id'] as String,
    voiceId: j['voice_id'] as String,
    startSentenceId: j['start_sentence_id'] as String?,
    startChapterId: j['start_chapter_id'] as String?,
    skips: j['skips'] as String?,
    textVersion: (j['text_version'] as num?)?.toInt(),
    createdAt: DateTime.tryParse((j['created_at'] as String?) ?? ''),
    durations: {
      for (final e in ((j['durations'] as Map?) ?? const {}).entries)
        e.key as String: (e.value as num).toDouble(),
    },
    chunks: [
      for (final c in (j['chunks'] as List))
        StreamChunk(
          id: (c as Map)['id'] as String,
          index: (c['index'] as num?)?.toInt() ?? 0,
          sentenceIds: [
            for (final s in (c['sentence_ids'] as List? ?? const []))
              if (s is String) s,
          ],
          textLength: (c['text_length'] as num?)?.toInt() ?? 0,
          chapterId: c['chapter_id'] as String?,
          skipped: c['skipped'] == true,
          textHash: c['hash'] as String?,
        ),
    ],
  );
}

/// What a saved chunk's `.json` holds: the word timings (the desktop's own
/// sidecar, trimmed) and the length of the audio.
class SavedChunkMeta {
  const SavedChunkMeta(this.durationS, this.wordsJson);
  final double? durationS;

  /// `{"words": [...]}` as the desktop sends it; null when none were saved.
  final Map<String, dynamic>? wordsJson;
}

/// In-memory view of one book's saved chunks: which parts are on the phone
/// and how long each is. Kept up to date by [ChunkStore.saveChunk], so hot
/// paths (the player's duration refresh) never touch the disk per chunk.
class SavedIndex {
  /// Ids whose `.opus` is saved.
  final Set<String> ids = {};

  /// Seconds of audio per saved id, where known.
  final Map<String, double> durations = {};

  /// Ids whose `.json` was already read for a duration (read at most once).
  final Set<String> metaRead = {};
  bool loaded = false;
}

/// The phone's local copy of synthesized books, chunk by chunk:
///
///     <base>/chunks/<doc>/book.json        BookManifest (chunk list)
///     <base>/chunks/<doc>/<chunk>.opus     Ogg/Opus audio (base speed)
///     <base>/chunks/<doc>/<chunk>.json     word timings + duration
///     <base>/chunks/<doc>/text.json        the book's chapters (BookText)
///     <base>/chunks/<doc>/chunks.json      the book's text for read-along
///     <base>/chunks/<doc>/images/<name>    the book's pictures (read-along)
///     <base>/chunks/<doc>--next/           the same book in a new voice,
///                                          until it is complete
///     <base>/chunks/<doc>--old/            the old voice, for the moment
///                                          the two are swapped
///
/// Saved audio is never deleted before its replacement is complete: a book
/// coming in another voice is saved in its own folder ([replacementId], used
/// as the doc id of every method here), and [promote] puts it in place.
///
/// A chunk counts as saved once its `.opus` exists; files are written under
/// a temporary name and renamed, the `.opus` last, so the app dying never
/// leaves a half chunk that looks saved. The phone itself dying (no power)
/// can: parts are not flushed to the disk one by one (a flush takes a phone
/// some 15 ms, which held a download at 2 MB/s whatever the Wi-Fi did), but
/// together ([flush]), before `size.json` counts them. Those saved after
/// that are looked at when the book is read again ([dropDamaged]).
class ChunkStore {
  ChunkStore(this.baseDir, {this.flush = flushDisk});
  final Directory baseDir;

  /// Has everything written so far on the disk when it completes.
  final Future<void> Function() flush;

  static final _safe = RegExp(r'^[A-Za-z0-9_-]{1,128}$');

  static String _name(String id) => _safe.hasMatch(id)
      ? id
      : throw ArgumentError.value(id, 'id', 'not a plain id');

  Directory bookDir(String docId) =>
      Directory(p.join(baseDir.path, 'chunks', _name(docId)));
  File _file(String docId, String name) =>
      File(p.join(bookDir(docId).path, name));
  File opusFile(String docId, String chunkId) =>
      _file(docId, '${_name(chunkId)}.opus');
  File jsonFile(String docId, String chunkId) =>
      _file(docId, '${_name(chunkId)}.json');

  /// Where [BookTextLoader] keeps the book's chapters for this book.
  String bookTextPath(String docId) => _file(docId, 'text.json').path;

  /// Where the read-along text of this book is kept.
  String textChunksPath(String docId) => _file(docId, 'chunks.json').path;

  /// A picture of the book, by its content-hashed file name (see
  /// [BookImage.name]); anything else is refused so a name can't leave the
  /// folder.
  File imageFile(String docId, String name) {
    if (!_imageName.hasMatch(name)) {
      throw ArgumentError.value(name, 'name', 'not a plain image name');
    }
    return File(p.join(bookDir(docId).path, 'images', name));
  }

  static final _imageName = RegExp(
    r'^[A-Za-z0-9_-]{1,128}\.(jpg|jpeg|png|gif|webp)$',
  );

  Future<Uint8List?> readImage(String docId, String name) async {
    try {
      final f = imageFile(docId, name);
      if (!await f.exists()) return null;
      return await f.readAsBytes();
    } catch (_) {
      return null;
    }
  }

  bool hasImage(String docId, String name) {
    try {
      return imageFile(docId, name).existsSync();
    } catch (_) {
      return false;
    }
  }

  /// Saves a picture (atomically, like the chunks); returns the bytes written.
  Future<int> saveImage(String docId, String name, Uint8List bytes) async {
    final f = imageFile(docId, name);
    await f.parent.create(recursive: true);
    await _atomicWrite(f, bytes);
    return bytes.length;
  }

  /// Removes the saved pictures only (a book kept for its export download).
  Future<void> deleteImages(String docId) async {
    try {
      final d = Directory(p.join(bookDir(docId).path, 'images'));
      if (await d.exists()) await d.delete(recursive: true);
    } catch (_) {}
  }

  final _index = <String, SavedIndex>{};
  final _indexLoads = <String, Future<SavedIndex>>{};
  final _hasBook = <String>{};

  bool hasBook(String docId) {
    if (_hasBook.contains(docId)) return true;
    try {
      final has = _file(docId, 'book.json').existsSync();
      if (has) _hasBook.add(docId);
      return has;
    } catch (_) {
      return false;
    }
  }

  /// The saved-chunk index of a book; the directory is listed once (async),
  /// after that [saveChunk] keeps it current.
  Future<SavedIndex> savedIndex(String docId) {
    final idx = _index[docId];
    if (idx != null && idx.loaded) return Future.value(idx);
    return _indexLoads[docId] ??= () async {
      final i = _index.putIfAbsent(docId, SavedIndex.new);
      try {
        i.ids.addAll(await savedIds(docId));
      } finally {
        _indexLoads.remove(docId);
      }
      i.loaded = true;
      return i;
    }();
  }

  Future<BookManifest?> manifest(String docId) async {
    try {
      final f = _file(docId, 'book.json');
      if (!await f.exists()) return null;
      return await readJsonFile(f.path, _manifestFromJson);
    } catch (_) {
      return null;
    }
  }

  /// Writes the chunk list, in the folder of [folder] (a [replacementId])
  /// when given, else in the book's own.
  Future<void> writeManifest(BookManifest m, {String? folder}) async {
    final id = folder ?? m.docId;
    final f = _file(id, 'book.json');
    await f.parent.create(recursive: true);
    await _atomicWrite(f, utf8.encode(jsonEncode(m.toJson())));
    _hasBook.add(id);
  }

  // ---- replacing a book's audio (a new voice) ---------------------------

  /// What the copy of [docId] in a new voice is saved under until it is
  /// complete; goes wherever a doc id does in this class.
  static String replacementId(String docId) => '$docId--next';

  Directory _oldDir(String docId) => bookDir('$docId--old');

  /// Whether a copy in a new voice is (partly) saved beside the book.
  bool hasReplacement(String docId) => hasBook(replacementId(docId));

  Future<void> deleteReplacement(String docId) =>
      _deleteFolder(replacementId(docId));

  final _holds = <String, int>{};
  final _free = <String, Completer<void>>{};

  /// How much of the book is saved, in seconds of audio; null when nothing
  /// is.
  Future<({bool whole, double seconds})?> savedAmount(String docId) async {
    final m = await manifest(docId);
    if (m == null) return null;
    final idx = await savedIndex(docId);
    var whole = true, any = false, s = 0.0;
    for (final c in m.playable) {
      if (idx.ids.contains(c.id)) {
        any = true;
        s += m.durations[c.id] ?? idx.durations[c.id] ?? 0;
      } else {
        whole = false;
      }
    }
    return any ? (whole: whole, seconds: s) : null;
  }

  /// Keeps the saved audio of [docId] as it is while the player has the book
  /// open: [promote] waits, so a voice never changes under a playing book.
  /// Call the result to let go.
  void Function() hold(String docId) {
    _holds[docId] = (_holds[docId] ?? 0) + 1;
    var held = true;
    return () {
      if (!held) return;
      held = false;
      final left = _holds[docId]! - 1;
      if (left > 0) {
        _holds[docId] = left;
        return;
      }
      _holds.remove(docId);
      _free.remove(docId)?.complete();
    };
  }

  bool isHeld(String docId) => _holds.containsKey(docId);

  /// Completes once nothing [hold]s the book.
  Future<void> whenFree(String docId) => isHeld(docId)
      ? (_free[docId] ??= Completer<void>()).future
      : Future.value();

  /// Puts the complete replacement in the place of the saved book and deletes
  /// the old audio. The book's text and pictures are kept. False (nothing
  /// changed) while the book is held or when there is no replacement.
  ///
  /// The renames are done in one go, without other code running in between;
  /// if the app is killed halfway, [recoverSwap] finishes them.
  bool promote(String docId) {
    if (isHeld(docId) || !hasReplacement(docId)) return false;
    final next = replacementId(docId);
    final dir = bookDir(docId), old = _oldDir(docId);
    if (old.existsSync()) old.deleteSync(recursive: true);
    if (dir.existsSync()) dir.renameSync(old.path);
    try {
      bookDir(next).renameSync(dir.path);
    } catch (_) {
      if (old.existsSync()) old.renameSync(dir.path); // as it was
      rethrow;
    }
    _forget(docId);
    _forget(next);
    _hasBook.add(docId);
    _moveTextBack(docId);
    unawaited(_deleteDir(old));
    return true;
  }

  /// Moves the text and pictures from the old folder to the new one.
  void _moveTextBack(String docId) {
    final dir = bookDir(docId), old = _oldDir(docId);
    for (final n in const [
      'text.json',
      'chunks.json',
      'chunks.json.learning.json',
      'images',
    ]) {
      final from = p.join(old.path, n), to = p.join(dir.path, n);
      try {
        final type = FileSystemEntity.typeSync(from);
        if (type == FileSystemEntityType.notFound ||
            FileSystemEntity.typeSync(to) != FileSystemEntityType.notFound) {
          continue;
        }
        // The translation goes by its text; the new audio has another one
        // when the old one stayed behind.
        if (n.endsWith('.learning.json') &&
            File(p.join(old.path, 'chunks.json')).existsSync()) {
          continue;
        }
        type == FileSystemEntityType.directory
            ? Directory(from).renameSync(to)
            : File(from).renameSync(to);
      } catch (_) {} // fetched again when missing
    }
  }

  /// Finishes a [promote] the app was killed in the middle of, and removes a
  /// replacement that never got its chunk list. Call before reading a book.
  Future<void> recoverSwap(String docId) async {
    try {
      final dir = bookDir(docId), old = _oldDir(docId);
      final next = bookDir(replacementId(docId));
      if (old.existsSync()) {
        if (!dir.existsSync()) {
          (hasReplacement(docId) ? next : old).renameSync(dir.path);
          _hasBook.remove(replacementId(docId));
        }
        _moveTextBack(docId);
        await _deleteDir(old);
      }
      if (!hasReplacement(docId)) await _deleteDir(next);
    } catch (_) {}
  }

  Future<void> _deleteDir(Directory d) async {
    try {
      if (await d.exists()) await d.delete(recursive: true);
    } catch (_) {}
  }

  static Future<void> _atomicWrite(
    File f,
    List<int> bytes, {
    bool sync = true,
  }) async {
    final tmp = File('${f.path}.tmp');
    try {
      await tmp.writeAsBytes(bytes, flush: sync);
      await tmp.rename(f.path);
    } catch (_) {
      try {
        if (await tmp.exists()) await tmp.delete(); // no half-written leftover
      } catch (_) {}
      rethrow;
    }
  }

  /// Removes `*.tmp` files a write that was cut short (app killed, phone out
  /// of space) left in the book's folder, its pictures included.
  Future<void> deleteStaleTemps(String docId) async {
    final dir = bookDir(docId);
    try {
      if (!await dir.exists()) return;
      await for (final e in dir.list(recursive: true)) {
        if (e is File && e.path.endsWith('.tmp')) {
          try {
            await e.delete();
          } catch (_) {}
        }
      }
    } catch (_) {}
  }

  /// Removes the `.tmp` leftovers of the files [names] only (no listing).
  Future<void> deleteTemps(String docId, List<String> names) async {
    for (final n in names) {
      try {
        final f = File('${_file(docId, n).path}.tmp');
        if (await f.exists()) await f.delete();
      } catch (_) {}
    }
  }

  List<int> _metaJson(double? durationS, List<ChunkWord>? words) => utf8.encode(
    jsonEncode({
      'duration_s': durationS,
      if (words != null && words.any((w) => w.exact))
        'timing_source': 'aligned',
      if (words != null)
        'words': [
          for (final w in words)
            {
              's': w.startS,
              'e': w.endS,
              'char_start': w.charStart,
              'char_end': w.charEnd,
            },
        ],
    }),
  );

  /// Saves one chunk; returns the bytes written.
  Future<int> saveChunk(
    String docId,
    String chunkId, {
    required Uint8List opus,
    required double? durationS,
    List<ChunkWord>? words,
  }) async {
    final dir = bookDir(docId);
    await dir.create(recursive: true);
    final meta = _metaJson(durationS, words);
    // Not flushed (see the class). Renamed in this order, so a part never
    // looks saved before its `.json` is written.
    await _atomicWrite(jsonFile(docId, chunkId), meta, sync: false);
    await _atomicWrite(opusFile(docId, chunkId), opus, sync: false);
    final idx = _index.putIfAbsent(docId, SavedIndex.new);
    idx.ids.add(chunkId);
    if (durationS != null) idx.durations[chunkId] = durationS;
    idx.metaRead.add(chunkId); // the duration is known (or known missing)
    return opus.length + meta.length;
  }

  /// Ids of the chunks that are fully saved.
  Future<Set<String>> savedIds(String docId) async {
    final dir = bookDir(docId);
    if (!await dir.exists()) return {};
    final out = <String>{};
    await for (final e in dir.list()) {
      if (e is File && e.path.endsWith('.opus')) {
        out.add(p.basenameWithoutExtension(e.path));
      }
    }
    return out;
  }

  /// Removes the saved parts that a phone losing power left empty or cut
  /// off; they are fetched again. Every part is checked for being empty,
  /// those newer than the last [flush] (`size.json`) from start to end.
  Future<void> dropDamaged(String docId) async {
    final dir = bookDir(docId).path, size = _sizeFile(docId).path;
    final Set<String> bad;
    try {
      bad = await Isolate.run(() => _damagedParts(dir, size));
    } catch (_) {
      return;
    }
    if (bad.isNotEmpty) await deleteParts(docId, bad);
  }

  /// Writes [text] to [path] so that it is either whole or not there.
  static Future<void> writeText(String path, String text) async {
    final f = File(path);
    await f.parent.create(recursive: true);
    await _atomicWrite(f, utf8.encode(text));
  }

  Future<Uint8List?> readOpus(String docId, String chunkId) async {
    try {
      final f = opusFile(docId, chunkId);
      if (!await f.exists()) return null;
      return await f.readAsBytes();
    } catch (_) {
      return null;
    }
  }

  bool hasOpus(String docId, String chunkId) {
    final idx = _index[docId];
    if (idx != null && idx.loaded) return idx.ids.contains(chunkId);
    try {
      return opusFile(docId, chunkId).existsSync();
    } catch (_) {
      return false;
    }
  }

  Future<SavedChunkMeta?> readMeta(String docId, String chunkId) async {
    try {
      final f = jsonFile(docId, chunkId);
      if (!await f.exists()) return null;
      final j = jsonDecode(await f.readAsString()) as Map<String, dynamic>;
      return SavedChunkMeta((j['duration_s'] as num?)?.toDouble(), j);
    } catch (_) {
      return null;
    }
  }

  Future<List<ChunkWord>?> readWords(String docId, String chunkId) async {
    final m = await readMeta(docId, chunkId);
    final j = m?.wordsJson;
    if (j == null || j['words'] == null) return null;
    return ChunkWord.listFromJson(j);
  }

  /// Bytes the book takes on the phone (every file of its folder).
  Future<int> sizeBytes(String docId) async {
    final dir = bookDir(docId);
    if (!await dir.exists()) return 0;
    var n = 0;
    await for (final e in dir.list()) {
      if (e is File) {
        try {
          n += await e.length();
        } catch (_) {}
      } else if (e is Directory && p.basename(e.path) == 'images') {
        await for (final f in e.list()) {
          if (f is File) {
            try {
              n += await f.length();
            } catch (_) {}
          }
        }
      }
    }
    return n;
  }

  /// Where the byte total of a book's saved parts is cached (see
  /// [cachedSize]); [sizeBytes] stats every file, which is slow for a book of
  /// thousands of parts.
  File _sizeFile(String docId) => _file(docId, 'size.json');

  /// The cached byte total, or null when there is none or it does not match
  /// [parts] (the number of saved parts now on disk: a mismatch means it is
  /// stale, e.g. the app was killed between saving parts and writing it).
  Future<int?> cachedSize(String docId, int parts) async {
    try {
      final f = _sizeFile(docId);
      if (!await f.exists()) return null;
      final j = jsonDecode(await f.readAsString()) as Map<String, dynamic>;
      if ((j['parts'] as num?)?.toInt() != parts) return null;
      return (j['bytes'] as num?)?.toInt();
    } catch (_) {
      return null;
    }
  }

  /// The cached byte total and part count as written, without checking
  /// them against the folder; null when there is none.
  Future<({int bytes, int parts})?> sizeCache(String docId) async {
    try {
      final f = _sizeFile(docId);
      if (!await f.exists()) return null;
      final j = jsonDecode(await f.readAsString()) as Map<String, dynamic>;
      final b = (j['bytes'] as num?)?.toInt();
      final n = (j['parts'] as num?)?.toInt();
      return b == null || n == null ? null : (bytes: b, parts: n);
    } catch (_) {
      return null;
    }
  }

  Future<void> writeSizeCache(String docId, int bytes, int parts) async {
    final f = _sizeFile(docId);
    await f.parent.create(recursive: true);
    await _atomicWrite(
      f,
      utf8.encode(jsonEncode({'bytes': bytes, 'parts': parts})),
    );
  }

  Future<void> deleteSizeCache(String docId) async {
    try {
      await _sizeFile(docId).delete();
    } catch (_) {}
  }

  /// Removes the saved parts [chunkIds] (audio and timings) of a book and
  /// keeps the rest of it (chunk list, text, pictures).
  Future<void> deleteParts(String docId, Iterable<String> chunkIds) async {
    final idx = _index[docId];
    for (final id in chunkIds) {
      idx?.ids.remove(id);
      idx?.durations.remove(id);
      idx?.metaRead.remove(id);
      for (final f in [opusFile(docId, id), jsonFile(docId, id)]) {
        try {
          await f.delete();
        } catch (_) {}
      }
    }
    await deleteSizeCache(docId);
  }

  /// Deletes everything saved of a book; with [keepImages] all but its
  /// pictures (an audiobook file of it shows them too).
  Future<void> deleteBook(String docId, {bool keepImages = false}) async {
    await deleteReplacement(docId);
    await _deleteDir(_oldDir(docId));
    if (!keepImages) return _deleteFolder(docId);
    _forget(docId);
    try {
      await for (final e in bookDir(docId).list()) {
        if (p.basename(e.path) == 'images') continue;
        try {
          await e.delete(recursive: true);
        } catch (_) {}
      }
    } catch (_) {} // not there
  }

  /// Counts the times the folder of [docId] got other parts than it had
  /// under the same ids (another text or voice, or deleted), so a book being
  /// played from it can tell.
  int changes(String docId) => _changes[docId] ?? 0;
  final _changes = <String, int>{};
  void noteChanged(String docId) => _changes[docId] = changes(docId) + 1;

  void _forget(String id) {
    noteChanged(id);
    _index.remove(id);
    _indexLoads.remove(id);
    _hasBook.remove(id);
  }

  Future<void> _deleteFolder(String id) async {
    _forget(id);
    await _deleteDir(bookDir(id));
  }
}

BookManifest _manifestFromJson(Object? j) =>
    BookManifest.fromJson(j as Map<String, dynamic>);

/// True when [e] is a write failing because the phone has no space left
/// (ENOSPC, errno 28).
bool isOutOfSpace(Object e) {
  if (e is! FileSystemException) return false;
  final os = e.osError;
  if (os != null && os.errorCode == 28) return true;
  final text = '${e.message} ${os?.message ?? ''}'.toLowerCase();
  return text.contains('no space left') || text.contains('not enough space');
}

Set<String> _damagedParts(String dir, String sizeFile) {
  final d = Directory(dir);
  if (!d.existsSync()) return const {};
  final flushed = FileStat.statSync(sizeFile);
  // A little earlier, for clocks that count in whole seconds.
  final since = flushed.type == FileSystemEntityType.notFound
      ? null
      : flushed.modified.subtract(const Duration(seconds: 5));
  final bad = <String>{};
  for (final e in d.listSync()) {
    if (e is! File || !e.path.endsWith('.opus')) continue;
    try {
      final s = e.statSync();
      if (s.size == 0 ||
          ((since == null || s.modified.isAfter(since)) &&
              !isWholeOgg(e.readAsBytesSync()))) {
        bad.add(p.basenameWithoutExtension(e.path));
      }
    } catch (_) {}
  }
  return bad;
}

/// Whether [b] is not an Ogg file that was cut off: its pages end where the
/// file does. A file that isn't Ogg at all counts as whole, unless it is
/// empty or zeros.
bool isWholeOgg(Uint8List b) {
  bool ogg(int at) =>
      b[at] == 0x4F &&
      b[at + 1] == 0x67 &&
      b[at + 2] == 0x67 &&
      b[at + 3] == 0x53;
  if (b.length < 4) return b.isNotEmpty;
  if (!ogg(0)) return b[0] != 0 || b[1] != 0 || b[2] != 0 || b[3] != 0;
  var at = 0;
  while (at < b.length) {
    if (at + 27 > b.length || !ogg(at)) return false;
    final segments = b[at + 26];
    if (at + 27 + segments > b.length) return false;
    var body = 0;
    for (var i = 0; i < segments; i++) {
      body += b[at + 27 + i];
    }
    at += 27 + segments + body;
  }
  return at == b.length;
}
