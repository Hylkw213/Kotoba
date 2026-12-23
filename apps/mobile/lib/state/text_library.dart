import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'package:flutter/foundation.dart';
import 'package:path/path.dart' as p;

import '../player/text_source.dart';
import '../protocol/download_api.dart';
import '../protocol/models.dart';

/// The text of every book in the library, kept on the phone so the phone
/// voice can read any of them without the computer:
///
///     <base>/texts/index.json           which books, and which text
///     <base>/texts/<doc>/chunks.json    the book's parts
///     <base>/texts/<doc>/text.json      chapters, sentences, italics
///
/// [sync] brings it up to date with the computer's library. Text only (a
/// novel is about a megabyte), and apart from the downloaded books, which
/// keep the text their audio was made from.
class TextLibrary extends ChangeNotifier {
  TextLibrary({required Directory baseDir, required this.api})
    : _dir = Directory(p.join(baseDir.path, 'texts')) {
    _load();
  }
  final Directory _dir;
  final DownloadApi? Function() api;

  /// The books whose text is here, as the computer described them then.
  final Map<String, DocSummary> _books = {};

  static final _safe = RegExp(r'^[A-Za-z0-9_-]{1,128}$');

  File get _index => File(p.join(_dir.path, 'index.json'));

  void _load() {
    try {
      final f = _index;
      if (!f.existsSync()) return;
      for (final j in jsonDecode(f.readAsStringSync()) as List) {
        final d = DocSummary.fromJson(j as Map<String, dynamic>);
        _books[d.id] = d;
      }
    } catch (_) {} // fetched again
  }

  Future<void> _save() async {
    await _dir.create(recursive: true);
    final tmp = File('${_index.path}.tmp');
    await tmp.writeAsString(
      jsonEncode([for (final d in _books.values) d.toJson()]),
    );
    await tmp.rename(_index.path);
  }

  bool has(String docId) => _books.containsKey(docId);

  /// The book as it was when its text was saved; null when it isn't here.
  DocSummary? doc(String docId) => _books[docId];

  /// Languages of the books here, the most common first.
  List<String> get languages {
    final n = <String, int>{};
    for (final d in _books.values) {
      final l = d.language;
      if (l != null && l.isNotEmpty) n[l] = (n[l] ?? 0) + 1;
    }
    return n.keys.toList()..sort((a, b) => n[b]!.compareTo(n[a]!));
  }

  String _path(String docId, String name) => _safe.hasMatch(docId)
      ? p.join(_dir.path, docId, name)
      : throw ArgumentError.value(docId, 'docId', 'not a plain id');
  String chunksPath(String docId) => _path(docId, 'chunks.json');
  String bookTextPath(String docId) => _path(docId, 'text.json');

  List<DocSummary>? _next;
  Future<void>? _running;
  bool Function(String docId) _keep = _none;
  static bool _none(String _) => false;

  /// Fetches the text of the books in [docs] that are new here, or whose
  /// text or skipped parts changed, and forgets books that are gone from the
  /// computer, except those to [keep] (in the phone's Library). One at a
  /// time; what a lost connection leaves undone comes with the next listing.
  Future<void> sync(
    List<DocSummary> docs, {
    bool Function(String docId) keep = _none,
  }) {
    _next = docs;
    _keep = keep;
    return _running ??= () async {
      try {
        for (var now = _next; now != null; now = _next) {
          _next = null;
          await _sync(now);
        }
      } finally {
        _running = null;
      }
    }();
  }

  Future<void> _sync(List<DocSummary> docs) async {
    final ids = {for (final d in docs) d.id};
    for (final id in _books.keys.toList()) {
      if (!ids.contains(id) && !_keep(id)) await _forget(id);
    }
    // The phone's Library first: those are the books read here.
    final order = [
      for (final d in docs)
        if (_keep(d.id)) d,
      for (final d in docs)
        if (!_keep(d.id)) d,
    ];
    for (final d in order) {
      if (_next != null) return; // a newer listing takes over
      if (!await _fetch(d)) return;
    }
  }

  /// The text of [doc] now (a book just sent to the phone), unless it is
  /// here already.
  Future<void> fetch(DocSummary doc) async {
    // After a listing that is running: one book at a time.
    await _running;
    await _fetch(doc);
  }

  /// False when nothing more can be fetched now (offline, the phone full).
  Future<bool> _fetch(DocSummary d) async {
    final have = _books[d.id];
    if (!d.isReady || !_safe.hasMatch(d.id)) return true;
    if (have != null &&
        have.textVersion == d.textVersion &&
        have.skips == d.skips) {
      if (have.title != d.title || have.language != d.language) {
        _books[d.id] = d;
        await _save();
      }
      return true;
    }
    final a = api();
    if (a == null) return false;
    try {
      final chunks = await a.getTextChunks(d.id);
      final text = await a.getBookText(d.id);
      if (chunks.isEmpty) return true;
      await Directory(p.join(_dir.path, d.id)).create(recursive: true);
      await writeTextSidecar(chunksPath(d.id), chunks);
      await File(
        bookTextPath(d.id),
      ).writeAsString(jsonEncode(text.withVersion(d.textVersion).toJson()));
      _books[d.id] = d;
      await _save();
      notifyListeners();
    } on ApiException {
      return true; // this book's text isn't there (yet)
    } on FileSystemException {
      return false; // the phone is full
    } catch (_) {
      return false; // the connection went: the next listing goes on
    }
    return true;
  }

  Future<void> _forget(String docId) async {
    _books.remove(docId);
    try {
      await Directory(p.join(_dir.path, docId)).delete(recursive: true);
    } catch (_) {}
    try {
      await _save();
    } catch (_) {}
    notifyListeners();
  }
}
