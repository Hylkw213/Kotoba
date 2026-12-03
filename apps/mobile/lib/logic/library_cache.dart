import 'dart:convert';

import '../protocol/models.dart';

/// The Library as last loaded from the desktop, kept on the phone so the
/// Library tab works offline (`DesktopStore.cachedLibrary`).
typedef CachedLibrary = ({
  List<DocSummary> docs,
  List<PhoneCollection> collections,
});

/// Docs and collections as one string to store.
String encodeLibraryCache(
  List<DocSummary> docs,
  List<PhoneCollection> collections,
) => jsonEncode({
  'docs': [for (final d in docs) d.toJson()],
  'collections': [for (final c in collections) c.toJson()],
});

/// The stored library; null when there is none or it can't be read.
CachedLibrary? decodeLibraryCache(String? raw) {
  if (raw == null) return null;
  try {
    final j = jsonDecode(raw) as Map<String, dynamic>;
    return (
      docs: [
        for (final d in j['docs'] as List)
          DocSummary.fromJson(d as Map<String, dynamic>),
      ],
      collections: [
        for (final c in (j['collections'] as List?) ?? const [])
          PhoneCollection.fromJson(c as Map<String, dynamic>),
      ],
    );
  } catch (_) {
    return null;
  }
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
