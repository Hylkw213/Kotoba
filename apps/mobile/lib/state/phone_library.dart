import 'dart:convert';
import 'dart:io';

import 'package:flutter/foundation.dart';

import '../protocol/models.dart';

/// The computer's books that are on this phone (#344): sent to it, or
/// played or downloaded here. Together with the phone's own books
/// ([LocalBooks]) they are the Library, the same whether the computer is
/// in reach or not.
///
/// Each book is kept as the computer last described it, so the Library can
/// show it offline; [refresh] brings that up to date. Taking a book out
/// ([remove]) never touches the computer's copy.
///
///     <base>/phone_library.json   [{"doc": {...}, "added_at": "..."}]
class PhoneLibrary extends ChangeNotifier {
  PhoneLibrary({required this.file, Iterable<DocSummary> Function()? seed}) {
    _load(seed);
  }

  final File file;
  final _books = <String, ({DocSummary doc, DateTime addedAt})>{};

  bool contains(String docId) => _books.containsKey(docId);

  DocSummary? doc(String docId) => _books[docId]?.doc;

  Set<String> get ids => _books.keys.toSet();

  /// Newest added first. The same list until something changes.
  List<DocSummary> get docs => _docs ??= [
    for (final b
        in _books.values.toList()
          ..sort((a, b) => b.addedAt.compareTo(a.addedAt)))
      b.doc,
  ];
  List<DocSummary>? _docs;

  void _load(Iterable<DocSummary> Function()? seed) {
    try {
      if (file.existsSync()) {
        final read = <String, ({DocSummary doc, DateTime addedAt})>{};
        for (final j in jsonDecode(file.readAsStringSync()) as List) {
          final m = j as Map<String, dynamic>;
          final d = DocSummary.fromJson(m['doc'] as Map<String, dynamic>);
          read[d.id] = (
            doc: d,
            addedAt:
                DateTime.tryParse(m['added_at'] as String? ?? '') ??
                DateTime.fromMillisecondsSinceEpoch(0),
          );
        }
        _books.addAll(read);
        return;
      }
    } catch (_) {
      // Unreadable: start again from what is on the phone, and keep the
      // file aside rather than write over it.
      try {
        file.renameSync('${file.path}.bad');
      } catch (_) {}
    }
    // The first start of a version with a Library of its own: what was
    // downloaded or listened to here stays in it.
    final first = seed?.call() ?? const <DocSummary>[];
    final at = DateTime.now();
    var i = 0;
    for (final d in first) {
      _books[d.id] = (
        doc: d,
        addedAt: at.subtract(Duration(milliseconds: i++)),
      );
    }
    _save();
  }

  /// Written at once, not in the background: a list of books is small, and
  /// a change is never lost to a write still waiting.
  Future<void> _save() async {
    try {
      file.parent.createSync(recursive: true);
      final tmp = File('${file.path}.tmp');
      tmp.writeAsStringSync(
        jsonEncode([
          for (final b in _books.values)
            {'doc': b.doc.toJson(), 'added_at': b.addedAt.toIso8601String()},
        ]),
        flush: true,
      );
      tmp.renameSync(file.path);
    } catch (_) {
      // Written again with the next change.
    }
  }

  /// Puts [doc] in the Library (again at the top when it was there).
  ///
  /// A bare [doc] (no filename: a row of the computer's queue, a file it
  /// sent) knows only the title, and never replaces what is known already.
  Future<void> add(DocSummary doc) async {
    final had = _books[doc.id];
    if (had != null && doc.filename.isEmpty) return;
    _books[doc.id] = (doc: doc, addedAt: had?.addedAt ?? DateTime.now());
    _docs = null;
    if (had == null) notifyListeners();
    return _save();
  }

  Future<void> addAll(Iterable<DocSummary> docs) async {
    var any = false;
    final at = DateTime.now();
    for (final d in docs) {
      final had = _books[d.id];
      _books[d.id] = (doc: d, addedAt: had?.addedAt ?? at);
      any |= had == null;
    }
    _docs = null;
    if (any) notifyListeners();
    await _save();
  }

  Future<void> remove(String docId) async {
    if (_books.remove(docId) == null) return;
    _docs = null;
    notifyListeners();
    await _save();
  }

  /// The computer's library as it was just listed: the books here take its
  /// newest details (title, progress, voice). A book the computer no longer
  /// has stays: what is on the phone is the phone's.
  Future<void> refresh(List<DocSummary> computer) async {
    var changed = false;
    for (final d in computer) {
      final had = _books[d.id];
      if (had == null || _same(had.doc, d)) continue;
      _books[d.id] = (doc: d, addedAt: had.addedAt);
      changed = true;
    }
    if (!changed) return;
    _docs = null;
    notifyListeners();
    await _save();
  }

  static bool _same(DocSummary a, DocSummary b) =>
      jsonEncode(a.toJson()) == jsonEncode(b.toJson());
}
