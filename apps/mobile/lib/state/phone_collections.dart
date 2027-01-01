import 'dart:convert';
import 'dart:io';

import 'package:flutter/foundation.dart';

import '../logic/collection_name.dart';
import '../logic/uuid.dart';
import '../protocol/models.dart';

/// The name is taken by another collection on this phone.
class CollectionNameTaken implements Exception {
  const CollectionNameTaken();
}

/// What an import brings in: new collections, and books new to collections
/// that were here already.
typedef CollectionsImport = ({int created, int extended, int books});

/// The phone's own collections (ADR 62). Nothing here is sent to the
/// computer, and nothing the computer does changes them: only an import the
/// user asks for ([import]) adds to them.
///
/// A book is known by its id, the same whether it is on the phone or only on
/// the computer, and unique over computers; the phone's own books have ids of
/// their own (`LocalBooks.owns`). An id no list knows now stays, unseen: the
/// book may come (back) to the phone.
///
///     <base>/phone_collections.json
///         [{"id": "...", "name": "...", "document_ids": ["doc-..."]}]
class PhoneCollections extends ChangeNotifier {
  /// [takeOver] gives the collections to start with where the phone has none
  /// of its own yet: the computer's, as an older version showed them. Asked
  /// once; the file is there from then on, also when it is empty.
  PhoneCollections({
    required this.file,
    List<PhoneCollection> Function()? takeOver,
  }) {
    _load(takeOver);
  }

  final File file;

  /// In the user's order. Another list after every change.
  List<PhoneCollection> get all => _all;
  List<PhoneCollection> _all = const [];
  bool _saved = false;

  void _load(List<PhoneCollection> Function()? takeOver) {
    var first = const <PhoneCollection>[];
    try {
      if (file.existsSync()) {
        _all = List.unmodifiable([
          for (final j in jsonDecode(file.readAsStringSync()) as List)
            PhoneCollection.fromJson(j as Map<String, dynamic>),
        ]);
        _saved = true;
        return;
      }
      first = _merged(const [], takeOver?.call() ?? const []).all;
    } catch (_) {
      // Unreadable: start with none, and keep the file aside rather than
      // write over it.
      try {
        file.renameSync('${file.path}.bad');
      } catch (_) {}
    }
    _all = List.unmodifiable(first);
    save();
  }

  /// Whether the file has what is shown; writes it if a full phone kept it
  /// from being written at the first start. Until it is, what was taken over
  /// is nowhere else, and its source must stay.
  bool save() {
    try {
      if (!_saved) _write(_all);
    } catch (_) {} // tried again later, or written with the next change
    return _saved;
  }

  /// Written at once, not in the background: it is small, and a change is
  /// never lost to a write still waiting.
  void _write(List<PhoneCollection> all) {
    file.parent.createSync(recursive: true);
    final tmp = File('${file.path}.tmp');
    tmp.writeAsStringSync(
      jsonEncode([for (final c in all) c.toJson()]),
      flush: true,
    );
    tmp.renameSync(file.path);
    _saved = true;
  }

  /// Saves, then shows: a change that can't be written throws and is none.
  void _set(List<PhoneCollection> all) {
    _write(all);
    _all = List.unmodifiable(all);
    notifyListeners();
  }

  String _free(String name, {String? but}) {
    final clean = cleanCollectionName(name);
    final key = collectionNameKey(clean);
    if (_all.any((c) => c.id != but && collectionNameKey(c.name) == key)) {
      throw const CollectionNameTaken();
    }
    return clean;
  }

  /// Makes a collection, with [books] in it. Throws [CollectionNameTaken].
  void create(String name, {Iterable<String> books = const []}) => _set([
    ..._all,
    PhoneCollection(id: uuid4(), name: _free(name), bookIds: {...books}),
  ]);

  /// Throws [CollectionNameTaken].
  void rename(String id, String name) {
    final to = _free(name, but: id);
    _set([for (final c in _all) c.id == id ? c.copyWith(name: to) : c]);
  }

  void delete(String id) => _set([
    for (final c in _all)
      if (c.id != id) c,
  ]);

  /// Puts [books] in collection [id], or takes them out.
  void setBooks(String id, Iterable<String> books, bool inIt) => _set([
    for (final c in _all)
      if (c.id != id)
        c
      else
        c.copyWith(
          bookIds: inIt
              ? {...c.bookIds, ...books}
              : c.bookIds.difference({...books}),
        ),
  ]);

  /// Takes a book that is gone for good out of every collection.
  void forgetBook(String docId) {
    if (!_all.any((c) => c.bookIds.contains(docId))) return;
    _set([
      for (final c in _all) c.copyWith(bookIds: c.bookIds.difference({docId})),
    ]);
  }

  /// What [import] would do.
  CollectionsImport preview(List<PhoneCollection> computer) =>
      _merged(_all, computer).brought;

  /// Adds the [computer]'s collections to the phone's own: one with a name
  /// that is here gets the books it lacks, the others are made, in the
  /// computer's order. Nothing is removed or renamed, and a second time
  /// changes nothing.
  CollectionsImport import(List<PhoneCollection> computer) {
    final (:all, :brought) = _merged(_all, computer);
    if (brought.created + brought.extended > 0) _set(all);
    return brought;
  }

  static ({List<PhoneCollection> all, CollectionsImport brought}) _merged(
    List<PhoneCollection> own,
    List<PhoneCollection> computer,
  ) {
    final all = [...own];
    final keys = [for (final c in all) collectionNameKey(c.name)];
    final extended = <int>{};
    var books = 0;
    for (final c in computer) {
      final name = cleanCollectionName(c.name);
      final key = collectionNameKey(name);
      final at = keys.indexOf(key);
      if (at < 0) {
        all.add(PhoneCollection(id: uuid4(), name: name, bookIds: c.bookIds));
        keys.add(key);
        continue;
      }
      final missing = c.bookIds.difference(all[at].bookIds);
      if (missing.isEmpty) continue;
      all[at] = all[at].copyWith(bookIds: {...all[at].bookIds, ...missing});
      // Two of the computer's with one name (made before it refused that)
      // are one here: the second doesn't count as the phone's own.
      if (at < own.length) {
        extended.add(at);
        books += missing.length;
      }
    }
    return (
      all: all,
      brought: (
        created: all.length - own.length,
        extended: extended.length,
        books: books,
      ),
    );
  }
}
