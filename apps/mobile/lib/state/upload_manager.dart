import 'dart:io';

import 'package:flutter/foundation.dart';
import 'package:path/path.dart' as p;

import '../logic/labels.dart';
import '../platform.dart';
import '../protocol/kotoba_api.dart';
import '../protocol/models.dart';
import '../storage/stores.dart';
import 'app_state.dart';

/// The book formats Kotoba reads (the desktop's list), with the mime type they
/// are sent as, and the magic bytes of those that have them (a MOBI's come
/// after its 60-byte database header). Text has none: see [looksLikeText].
enum BookFormat {
  pdf('application/pdf', 0, [0x25, 0x50, 0x44, 0x46, 0x2D]), // %PDF-
  epub('application/epub+zip', 0, [0x50, 0x4B, 0x03, 0x04]), // zip
  mobi('application/x-mobipocket-ebook', 60, [
    0x42, 0x4F, 0x4F, 0x4B, 0x4D, 0x4F, 0x42, 0x49, // BOOKMOBI
  ]),
  docx(
    'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
    0,
    [0x50, 0x4B, 0x03, 0x04], // zip
  ),
  md('text/markdown', 0, []),
  txt('text/plain', 0, []);

  const BookFormat(this.mime, this.magicOffset, this.magic);

  final String mime;
  final int magicOffset;
  final List<int> magic;

  bool get isText => magic.isEmpty;

  /// Read by desktops newer than 0.2.0 only.
  bool get isDocument => isText || this == docx;

  List<String> get extensions => this == md ? ['md', 'markdown'] : [name];
}

/// The file extensions the picker offers.
final bookExtensions = [for (final f in BookFormat.values) ...f.extensions];

/// How many of a file's first bytes [hasBookMagic] needs.
const int kBookMagicBytes = 68;

/// How many of a file's first bytes [looksLikeText] gets.
const int kTextSampleBytes = 64 * 1024;

/// The format the name claims, else the one the mime type claims.
BookFormat? bookFormat(String name, [String? mime]) {
  final n = name.toLowerCase();
  for (final f in BookFormat.values) {
    if (f.extensions.any((e) => n.endsWith('.$e'))) return f;
  }
  if (mime == 'text/x-markdown') return BookFormat.md;
  for (final f in BookFormat.values) {
    if (mime == f.mime) return f;
  }
  return null;
}

bool isBookFile(String name, [String? mime]) => bookFormat(name, mime) != null;

/// True when [head] (a file's first [kBookMagicBytes]) matches the format
/// the name/mime claims.
bool hasBookMagic(List<int> head, BookFormat format) {
  final at = format.magicOffset;
  final magic = format.magic;
  if (head.length < at + magic.length) return false;
  for (var i = 0; i < magic.length; i++) {
    if (head[at + i] != magic[i]) return false;
  }
  return true;
}

/// Whether [head] (a file's first [kTextSampleBytes]) can be text: the
/// desktop's test for binary data (textpipe's text_reader.py) in short. The
/// desktop still looks at the whole file.
bool looksLikeText(List<int> head) {
  if (head.isEmpty) return false;
  bool starts(List<int> bom) =>
      head.length >= bom.length &&
      [for (var i = 0; i < bom.length; i++) head[i] == bom[i]].every((x) => x);
  // UTF-16/32 with a byte order mark is full of zeros.
  if (starts([0xFF, 0xFE]) ||
      starts([0xFE, 0xFF]) ||
      starts([0, 0, 0xFE, 0xFF])) {
    return true;
  }
  var odd = 0;
  for (final b in head) {
    if (b == 0) return false;
    final space = b >= 9 && b <= 13 && b != 11; // tab, LF, FF, CR
    if ((b < 0x20 && !space && b != 0x1A && b != 0x1B) || b == 0x7F) odd++;
  }
  return odd <= head.length * 0.005;
}

/// Sends books to the desktop; queues them persistently while it's not
/// reachable and uploads on the next connect.
class UploadManager extends ChangeNotifier {
  UploadManager({
    required this.queue,
    required this.app,
    required this.stagingDir,
    KeepAlive? keepAlive,
  }) : _keepAlive = keepAlive ?? NoopKeepAlive() {
    app.addListener(_onApp);
  }

  final UploadQueue queue;
  final AppState app;
  final Directory stagingDir;
  final KeepAlive _keepAlive;
  bool _busy = false;
  bool _wasConnected = false;
  String? _version;

  List<UploadItem> get items => queue.items;

  /// The files not sent yet: waiting, being sent, or refused. The Library
  /// shows them as books; a sent one is the computer's book from then on.
  List<UploadItem> get waiting => [
    for (final i in queue.items)
      if (i.status != UploadStatus.done) i,
  ];

  /// What is happening to [i], short enough for a book card's meta line.
  String shortStatus(UploadItem i) => switch (i.status) {
    UploadStatus.uploading => 'Sending… ${(i.progress * 100).round()}%',
    UploadStatus.failed => "Couldn't send",
    UploadStatus.done => 'Sent',
    UploadStatus.queued when isHeld(i) => 'Update Kotoba on your computer',
    UploadStatus.queued when !app.isPaired => 'Sent once you pair',
    UploadStatus.queued when !app.isConnected => 'Waits for your computer',
    UploadStatus.queued => 'Waiting to send',
  };

  /// The same in a sentence, for the file's menu.
  String longStatus(UploadItem i) => switch (i.status) {
    UploadStatus.uploading => 'Being sent to your computer.',
    UploadStatus.failed => i.error ?? "Couldn't send it to your computer.",
    UploadStatus.done => 'Sent to your computer.',
    UploadStatus.queued when isHeld(i) =>
      'Kotoba on your computer is too old for this kind of file. Update it '
          'there, and it is sent.',
    UploadStatus.queued when !app.isPaired =>
      'It is sent to Kotoba on your computer once this phone is paired.',
    UploadStatus.queued when !app.isConnected =>
      'It is sent to Kotoba on your computer when it is in reach.',
    UploadStatus.queued => 'About to be sent to your computer.',
  };

  void _onApp() {
    final c = app.isConnected;
    final v = app.desktopVersion;
    // A newer desktop may take the files an older one couldn't read.
    if (c && (!_wasConnected || v != _version)) flush();
    if (v != _version) notifyListeners();
    _wasConnected = c;
    _version = v;
  }

  /// Copies [path] into app storage (the source may be a cache file) and
  /// queues it. Returns null, or why it can't be added, for the user.
  ///
  /// [opened]: through "Open with" or Share, where the same file easily comes
  /// twice. It isn't added again while it still waits here, nor when the
  /// computer has this very file.
  Future<String?> enqueue(
    String path, {
    String? name,
    String? mime,
    bool opened = false,
  }) async => (await add(path, name: name, mime: mime, opened: opened)).problem;

  /// [enqueue], for a caller that follows the file: its [UploadItem.docId]
  /// says which book it became.
  Future<({UploadItem? item, String? problem})> add(
    String path, {
    String? name,
    String? mime,
    bool opened = false,
  }) async {
    ({UploadItem? item, String? problem}) no(String why) =>
        (item: null, problem: why);
    final fname = name ?? p.basename(path);
    final format = bookFormat(fname, mime);
    if (format == null) {
      return no(
        fname.toLowerCase().endsWith('.doc') || mime == 'application/msword'
            ? "Old Word documents (.doc) can't be read. Save it as .docx first."
            : "Kotoba can't read ${quoted(fname)}. $supportedBooks",
      );
    }
    // Cheap content check before queueing: the extension/mime is only a claim.
    final int size;
    try {
      final raf = await File(path).open();
      try {
        size = await raf.length();
        final head = await raf.read(
          format.isText ? kTextSampleBytes : kBookMagicBytes,
        );
        if (size == 0) return no('${quoted(fname)} is empty.');
        if (!(format.isText
            ? looksLikeText(head)
            : hasBookMagic(head, format))) {
          return no(
            '${quoted(fname)} ${switch (format) {
              BookFormat.docx => 'is damaged, has a password, or is no Word document.',
              BookFormat.txt || BookFormat.md => "isn't a text file.",
              _ => 'is damaged, or is no ${format.name.toUpperCase()}.',
            }}',
          );
        }
      } finally {
        await raf.close();
      }
    } catch (_) {
      return no("Couldn't open ${quoted(fname)}.");
    }
    var safe = fname;
    if (!isBookFile(safe)) {
      safe = '$safe.${format.name}';
    }
    if (opened) {
      final same = await _waitingAs(safe, size);
      if (same != null) return (item: same, problem: null);
    }
    final stamp = DateTime.now().microsecondsSinceEpoch;
    // Not by its name: Android takes 255 bytes, some 80 characters of
    // Japanese. The queue keeps the name.
    final dest = File(p.join(stagingDir.path, '$stamp${p.extension(safe)}'));
    try {
      await stagingDir.create(recursive: true);
      await File(path).copy(dest.path);
    } catch (_) {
      try {
        await dest.delete();
      } catch (_) {}
      return no(
        "Couldn't save ${quoted(fname)} on this phone. Is there enough space?",
      );
    }
    final item = await queue.add(dest.path, safe, reuse: opened);
    notifyListeners();
    flush();
    return (item: item, problem: null);
  }

  static const supportedBooks =
      'It reads PDF, EPUB, MOBI, Word (.docx), text and Markdown files.';

  Future<UploadItem?> _waitingAs(String name, int size) async {
    for (final i in List.of(items)) {
      if (i.status == UploadStatus.done || i.name != name) continue;
      try {
        if (await File(i.path).length() == size) return i;
      } catch (_) {}
    }
    return null;
  }

  /// What to say after [n] books were added: what happens to them now.
  /// [names] are the added files'.
  String addedMessage(List<String> names) {
    final n = names.length;
    if (!app.isPaired) {
      return 'Added. ${n == 1 ? "It's" : "They're"} sent once this phone is '
          'paired with your computer.';
    }
    if (names.any(_tooNew)) {
      return 'Added, but Kotoba on your computer is too old for this kind of '
          'file. Update it there first.';
    }
    if (app.isConnected) {
      return 'Sending ${n == 1 ? '1 book' : '$n books'} to your computer';
    }
    return 'Added. Your computer will process ${n == 1 ? 'it' : 'them'} when '
        "it's in reach.";
  }

  /// The paired desktop is known not to read this kind of file. Desktops that
  /// tell their version (after 0.2.0) read all of them.
  bool _tooNew(String name) =>
      app.desktopVersion == '' && (bookFormat(name)?.isDocument ?? false);

  /// Queued, but not sent: the computer has to be updated first.
  bool isHeld(UploadItem i) =>
      i.status == UploadStatus.queued && _tooNew(i.name);

  Future<void> retry(UploadItem i) async {
    i.status = UploadStatus.queued;
    i.error = null;
    await queue.save();
    notifyListeners();
    flush();
  }

  Future<void> remove(UploadItem i) async {
    try {
      await File(i.path).delete();
    } catch (_) {}
    await queue.remove(i.id);
    notifyListeners();
  }

  Future<void> flush() async {
    if (_busy) return;
    _busy = true;
    try {
      // Re-check after each round with no await between the check and
      // clearing `_busy`: an item enqueued during the round's tail (whose own
      // flush() bounced off `_busy`) must not be stranded.
      do {
        var any = false;
        while (app.isConnected && _hasQueued) {
          if (!any) {
            any = true;
            await _keepAlive.begin(
              'Sending books to ${app.desktop?.name ?? 'your computer'}',
            );
          }
          await _upload(queue.items.firstWhere(_sendable));
        }
        if (any) {
          await _keepAlive.end();
          app.bumpLibrary();
        }
      } while (app.isConnected && _hasQueued);
    } finally {
      _busy = false;
    }
  }

  bool get _hasQueued => queue.items.any(_sendable);
  bool _sendable(UploadItem i) => i.status == UploadStatus.queued && !isHeld(i);

  Future<void> _upload(UploadItem i) async {
    final api = app.api;
    if (api == null) return;
    final earlier = i.firstAttemptAt;
    i.firstAttemptAt ??= DateTime.now();
    i.status = UploadStatus.uploading;
    i.progress = 0;
    i.error = null;
    notifyListeners();
    await queue.save(); // persists firstAttemptAt before any bytes leave
    try {
      final f = File(i.path);
      if (!await f.exists()) {
        // Not a lost connection: trying again can never work.
        i.status = UploadStatus.failed;
        i.error = 'The file is no longer on this phone. Add it again.';
        await queue.save();
        notifyListeners();
        return;
      }
      // Desktops that tell their version know this very file again (`reuse`);
      // for older ones a book of the same name has to do.
      final knowsFiles = app.desktopVersion?.isNotEmpty ?? false;
      // A previous attempt (crash / lost response) may have landed: look for
      // the book on the desktop before sending it again.
      final landed = earlier == null || knowsFiles
          ? null
          : await _alreadyOnDesktop(api, i, earlier);
      if (landed != null) {
        i.docId = landed.id;
        i.status = UploadStatus.done;
        i.progress = 1;
        try {
          await f.delete();
        } catch (_) {}
        await queue.save();
        notifyListeners();
        return;
      }
      final book = await api.uploadDocument(
        f,
        filename: i.name,
        mime: bookFormat(i.name)?.mime,
        reuse: i.reuse || (knowsFiles && earlier != null),
        onProgress: (d, t) {
          i.progress = t == null || t == 0 ? 0 : d / t;
          notifyListeners();
        },
      );
      i.docId = book.id;
      i.status = UploadStatus.done;
      i.progress = 1;
      try {
        await f.delete();
      } catch (_) {}
      _setbacks.remove(i.id);
    } on ApiException catch (e) {
      if (await _notNow(i, e)) return;
      // The desktop looked at it and said no (not a transport problem).
      i.status = UploadStatus.failed;
      i.error = switch (e.status) {
        400 || 415 =>
          "Your computer can't read this file. It may be damaged or have a "
              'password.',
        413 => 'This file is too big for your computer.',
        _ => "Couldn't send. Try again",
      };
    } catch (e) {
      // Transport failure: keep it queued for the next connect.
      i.status = UploadStatus.queued;
      i.error = 'Waiting to send · sends when your computer is back';
      app.noteTransportError(e);
    }
    await queue.save();
    notifyListeners();
  }

  /// Times in a row each file met a computer that couldn't answer just now.
  final _setbacks = <String, int>{};

  /// How long to wait before sending again after such an answer.
  @visibleForTesting
  Duration setbackWait = const Duration(seconds: 3);

  /// Whether [e] says nothing about the file: this phone was removed (401),
  /// or Kotoba on the computer is just starting (502-504). It stays in line
  /// then; a few times at most for the latter.
  Future<bool> _notNow(UploadItem i, ApiException e) async {
    final starting = e.status >= 502 && e.status <= 504;
    final n = _setbacks[i.id] ?? 0;
    if (!e.unauthorized && (!starting || n >= 5)) {
      _setbacks.remove(i.id);
      return false;
    }
    i.status = UploadStatus.queued;
    i.error = null;
    await queue.save();
    notifyListeners();
    app.noteTransportError(e); // a 401 ends the connection
    if (starting) {
      _setbacks[i.id] = n + 1;
      await Future<void>.delayed(setbackWait);
    }
    return true;
  }

  /// A doc with this filename created after [since] (minus a little clock
  /// skew allowance) means the earlier attempt reached the desktop.
  Future<DocSummary?> _alreadyOnDesktop(
    KotobaApi api,
    UploadItem i,
    DateTime since,
  ) async {
    final docs = await api.listDocs();
    final cutoff = since.toUtc().subtract(const Duration(minutes: 2));
    final want = {
      i.name.toLowerCase(),
      sanitizeMultipartFilename(i.name).toLowerCase(),
    };
    for (final d in docs) {
      final created = DateTime.tryParse(d.createdAt ?? '');
      if (created == null || created.toUtc().isBefore(cutoff)) continue;
      if (want.contains(d.filename.toLowerCase())) return d;
    }
    return null;
  }

  @override
  void dispose() {
    app.removeListener(_onApp);
    super.dispose();
  }
}
