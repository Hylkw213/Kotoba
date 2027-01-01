import 'dart:convert';

import '../protocol/models.dart';

/// The computer's library as last loaded, as one string to store
/// (`DesktopStore.cachedLibrary`): its books show offline too.
String encodeLibraryCache(List<DocSummary> docs) => jsonEncode({
  'docs': [for (final d in docs) d.toJson()],
});

/// The stored library; null when there is none or it can't be read.
List<DocSummary>? decodeLibraryCache(String? raw) {
  if (raw == null) return null;
  try {
    final j = jsonDecode(raw) as Map<String, dynamic>;
    return [
      for (final d in j['docs'] as List)
        DocSummary.fromJson(d as Map<String, dynamic>),
    ];
  } catch (_) {
    return null;
  }
}

/// The computer's collections as versions before ADR 62 stored them: their
/// names in the stored library [cache], and which a book is in
/// (`collection_ids`) with the book, there and in [phoneLibrary]
/// (`phone_library.json`). Empty when there are none.
List<PhoneCollection> collectionsInCache(String? cache, String? phoneLibrary) {
  Object? read(String? raw) {
    try {
      return raw == null ? null : jsonDecode(raw);
    } catch (_) {
      return null;
    }
  }

  final library = read(cache);
  if (library is! Map) return const [];
  final books = <String, Set<String>>{};
  final seen = <String>{};
  void take(Object? doc) {
    if (doc case {'id': final String id} when seen.add(id)) {
      if (doc['collection_ids'] case final List<dynamic> ids) {
        for (final c in ids.whereType<String>()) {
          (books[c] ??= {}).add(id);
        }
      }
    }
  }

  // The listing is the newer one; the other has books it lacks.
  if (library['docs'] case final List<dynamic> docs) docs.forEach(take);
  if (read(phoneLibrary) case final List<dynamic> kept) {
    for (final b in kept) {
      if (b case {'doc': final Object doc}) take(doc);
    }
  }
  return [
    if (library['collections'] case final List<dynamic> all)
      for (final c in all)
        if (c case {'id': final String id, 'name': final String name})
          PhoneCollection(id: id, name: name, bookIds: books[id] ?? const {}),
  ];
}

/// With no stored library (e.g. the app was updated while offline): the
/// books on this phone, as far as the phone knows them, so they can still
/// be found and played from the Library.
List<DocSummary> docsOnPhone(Iterable<({String id, String title})> books) => [
  for (final b in books)
    DocSummary(
      id: b.id,
      title: b.title,
      filename: '',
      format: '',
      status: 'ready',
      hasCover: true,
    ),
];
