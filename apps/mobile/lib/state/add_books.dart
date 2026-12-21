import 'package:file_picker/file_picker.dart';

import '../epub/zip_file.dart' show EpubProblem;
import '../logic/labels.dart';
import 'local_books.dart';
import 'upload_manager.dart';

typedef BookFile = ({String path, String? name, String? mime});

/// Adds [files] and says what happened to them, for the user; null when there
/// were none. They go to the computer, or wait for it. Without a paired
/// computer the phone reads an EPUB itself ([local]).
///
/// [opened]: see [UploadManager.enqueue]. [problems]: files that already
/// failed, to be told along.
Future<String?> addBooks(
  UploadManager uploads,
  LocalBooks? local,
  List<BookFile> files, {
  bool opened = false,
  List<String> problems = const [],
}) async {
  final sent = <String>[], here = <String>[], bad = [...problems];
  for (final (:path, :name, :mime) in files) {
    final filename = name ?? path.split('/').last;
    if (local != null &&
        !uploads.app.isPaired &&
        bookFormat(filename, mime) == BookFormat.epub) {
      try {
        here.add((await local.add(path, filename: filename)).title);
      } on EpubProblem catch (e) {
        bad.add(e.message);
      }
      continue;
    }
    final problem = await uploads.enqueue(
      path,
      name: name,
      mime: mime,
      opened: opened,
    );
    problem == null ? sent.add(filename) : bad.add(problem);
  }
  final parts = [
    if (here.length == 1) 'Added ${quoted(here.single)}.',
    if (here.length > 1) 'Added ${here.length} books.',
    if (sent.isNotEmpty) uploads.addedMessage(sent),
    if (uploads.app.isPaired &&
        !uploads.app.isConnected &&
        sent.any((n) => bookFormat(n) == BookFormat.epub))
      'You can read ${sent.length == 1 ? 'it' : 'EPUBs'} on this phone now: '
          'see Library.',
    if (bad.length == 1) bad.single,
    if (bad.length > 1) "${bad.length} files can't be added. ${bad.first}",
  ];
  return parts.isEmpty ? null : parts.join(' ');
}

/// Lets the user choose files and adds them ([addBooks]).
Future<String?> pickBooks(UploadManager uploads, LocalBooks local) async {
  final res = await FilePicker.pickFiles(
    type: FileType.custom,
    allowedExtensions: bookExtensions,
  );
  return addBooks(uploads, local, [
    for (final f in res)
      if (f.path case final path?) (path: path, name: f.name, mime: null),
  ]);
}
