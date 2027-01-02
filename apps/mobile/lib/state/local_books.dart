import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'package:crypto/crypto.dart';
import 'package:flutter/foundation.dart';
import 'package:path/path.dart' as p;

import '../epub/epub_import.dart';
import '../epub/zip_file.dart' show EpubProblem;
import '../pdf/pdf_book.dart';
import 'upload_manager.dart' show BookFormat;
import '../protocol/models.dart';
import '../protocol/visible_text.dart';

/// A book being added: its file's name, and how far it is (0 to 1).
typedef Importing = ({String name, double progress});

/// Books this phone read by itself, without a computer:
///
///     <base>/local_books/<id>/book.json   what it is
///     <base>/local_books/<id>/book.epub   the file, to send on later
///                                          (book.pdf for a PDF)
///     <base>/local_books/<id>/...         see [importEpub], [importPdf]
///
/// The computer knows nothing of them: their ids ([owns]) are never sent to
/// it. The phone's voice reads them.
class LocalBooks extends ChangeNotifier {
  LocalBooks({required Directory baseDir})
    : _dir = Directory(p.join(baseDir.path, 'local_books')) {
    _load();
  }
  final Directory _dir;
  final _books =
      <String, ({DocSummary doc, int sentences, int lastRead, int bytes})>{};

  /// The book being added now.
  final importing = ValueNotifier<Importing?>(null);

  int get totalBytes => _books.values.fold(0, (n, b) => n + b.bytes);

  static const _prefix = 'phone-';

  /// Whether [docId] is a book of this phone alone.
  static bool owns(String docId) => docId.startsWith(_prefix);

  /// Whether the phone reads files of [format] itself.
  static bool reads(BookFormat? format) =>
      format == BookFormat.epub || format == BookFormat.pdf;

  /// Newest first. The same list until a book comes or goes.
  List<DocSummary> get docs =>
      _docs ??= [for (final b in _books.values) b.doc]
        ..sort((a, b) => b.createdAt!.compareTo(a.createdAt!));
  List<DocSummary>? _docs;

  DocSummary? doc(String docId) => _books[docId]?.doc;

  void _load() {
    try {
      if (!_dir.existsSync()) return;
      for (final d in _dir.listSync().whereType<Directory>()) {
        final id = p.basename(d.path);
        final about = File(p.join(d.path, 'book.json'));
        // Left by an import that was cut short.
        if (!about.existsSync()) {
          d.deleteSync(recursive: true);
          continue;
        }
        try {
          final j =
              jsonDecode(about.readAsStringSync()) as Map<String, dynamic>;
          final doc = DocSummary.fromJson(j['doc'] as Map<String, dynamic>);
          if (doc.id != id || !owns(id)) throw const FormatException();
          final sentences = (j['sentences'] as num).toInt();
          _books[id] = (
            doc: doc,
            sentences: sentences,
            // Books added before this was kept don't say.
            lastRead: (j['last_read'] as num? ?? sentences - 1).toInt(),
            bytes: (j['bytes'] as num? ?? 0).toInt(),
          );
        } catch (_) {
          // Can't be read now: not shown, but not thrown away either.
        }
      }
    } catch (_) {}
  }

  String _path(String docId, String name) => p.join(_dir.path, docId, name);
  String chunksPath(String docId) => _path(docId, 'chunks.json');
  String bookTextPath(String docId) => _path(docId, 'text.json');
  File coverFile(String docId) => File(_path(docId, 'cover'));

  /// The book's own file, as it was added.
  File bookFile(String docId) =>
      File(_path(docId, 'book.${doc(docId)?.format ?? 'epub'}'));

  static final _imageName = RegExp(r'^[0-9a-f]{24}\.(jpg|png|gif|webp)$');

  Future<Uint8List?> readImage(String docId, String name) async {
    if (!_imageName.hasMatch(name)) return null;
    try {
      return await File(_path(docId, p.join('images', name))).readAsBytes();
    } catch (_) {
      return null;
    }
  }

  /// How far sentence [id] is into the book, 0 to 1. At the last one that is
  /// read it is 1, as on the desktop (`reading_progress.is_last_read`).
  double? progressAt(String docId, String? id) {
    final n = int.tryParse(id?.split(':s').last ?? '');
    final b = _books[docId];
    if (n == null || b == null || b.sentences == 0) return null;
    return n >= b.lastRead ? 1 : (n / b.sentences).clamp(0.0, 1.0);
  }

  Future<void> _last = Future.value();

  /// Adds the EPUB or PDF at [path] (by [filename]), once however often it
  /// is added. Throws an [EpubProblem] when it can't be read; nothing is
  /// left behind then.
  Future<DocSummary> add(
    String path, {
    required String filename,
    void Function(double)? onProgress,
  }) {
    // One at a time: reading a book takes memory.
    final r = _last.then((_) => _add(path, filename, onProgress));
    _last = r.then<void>((_) {}, onError: (Object _) {});
    return r;
  }

  Future<DocSummary> _add(
    String path,
    String filename,
    void Function(double)? onProgress,
  ) async {
    Directory? into;
    importing.value = (name: filename, progress: 0);
    try {
      final hash = await sha256.bind(File(path).openRead()).first;
      final id = '$_prefix${hash.toString().substring(0, 32)}';
      final have = _books[id];
      if (have != null) return have.doc;
      into = Directory(p.join(_dir.path, id));
      if (await into.exists()) await into.delete(recursive: true);
      await into.create(recursive: true);
      final pdf = _isPdf(path, filename);
      // From our own copy: the file at [path] may be sent and deleted meanwhile.
      final own = await File(
        path,
      ).copy(_path(id, pdf ? 'book.pdf' : 'book.epub'));
      void progress(double v) {
        importing.value = (name: filename, progress: v);
        onProgress?.call(v);
      }

      final b = pdf
          ? await importPdf(own.path, into.path, onProgress: progress)
          : await importEpub(own.path, into.path, onProgress: progress);
      var bytes = 0;
      await for (final f in into.list(recursive: true)) {
        if (f is File) bytes += await f.length();
      }
      final doc = DocSummary(
        id: id,
        title: bookTitle(b.title, p.basenameWithoutExtension(filename)),
        filename: filename,
        format: pdf ? 'pdf' : 'epub',
        status: 'ready',
        hasCover: b.hasCover,
        createdAt: DateTime.now().toUtc().toIso8601String(),
        author: b.authors.isEmpty ? null : b.authors.join(', '),
        language: b.language,
        totalWords: b.words,
      );
      // Last: without it the folder counts as unfinished.
      final about = File(_path(id, 'book.json.part'));
      await about.writeAsString(
        jsonEncode({
          'doc': doc.toJson(),
          'sentences': b.sentences,
          'last_read': b.lastRead,
          'bytes': bytes,
        }),
        flush: true,
      );
      await about.rename(_path(id, 'book.json'));
      _books[id] = (
        doc: doc,
        sentences: b.sentences,
        lastRead: b.lastRead,
        bytes: bytes,
      );
      _docs = null;
      notifyListeners();
      return doc;
    } catch (e) {
      try {
        await into?.delete(recursive: true);
      } catch (_) {}
      if (e is EpubProblem) rethrow;
      throw const EpubProblem(
        "Couldn't save this book on the phone. Is there enough space?",
      );
    } finally {
      importing.value = null;
    }
  }

  /// A PDF by its name, else by its first bytes.
  static bool _isPdf(String path, String filename) {
    if (filename.toLowerCase().endsWith('.pdf')) return true;
    if (filename.toLowerCase().endsWith('.epub')) return false;
    try {
      final f = File(path).openSync();
      try {
        return String.fromCharCodes(f.readSync(5)) == '%PDF-';
      } finally {
        f.closeSync();
      }
    } catch (_) {
      return false;
    }
  }

  Future<void> remove(String docId) async {
    if (_books.remove(docId) == null) return;
    _docs = null;
    notifyListeners();
    try {
      await Directory(p.join(_dir.path, docId)).delete(recursive: true);
    } catch (_) {}
  }
}
