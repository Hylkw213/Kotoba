import 'package:file_picker/file_picker.dart';

import '../epub/zip_file.dart' show EpubProblem;
import '../logic/labels.dart';
import 'local_books.dart';
import 'upload_manager.dart';

typedef BookFile = ({String path, String? name, String? mime});

/// Adds [files] and says what happened to them, for the user; null when there
/// were none. The phone reads an EPUB or PDF itself ([local]): it goes in
/// the Library, paired or not (#344). Other files go to the computer, or
/// wait for it; so does everything with [toComputer] (the computer's page's
/// "Send a book"), and a PDF that is scanned or protected, which only the
/// computer can read.
///
/// [opened]: see [UploadManager.enqueue]. [problems]: files that already
/// failed, to be told along.
Future<String?> addBooks(
  UploadManager uploads,
  LocalBooks? local,
  List<BookFile> files, {
  bool opened = false,
  bool toComputer = false,
  List<String> problems = const [],
}) async {
  final sent = <String>[], here = <String>[], bad = [...problems];
  final scans = <String>[], locked = <String>[];
  for (final (:path, :name, :mime) in files) {
    final filename = name ?? path.split('/').last;
    if (local != null &&
        !toComputer &&
        LocalBooks.reads(bookFormat(filename, mime))) {
      try {
        here.add((await local.add(path, filename: filename)).title);
        continue;
      } on EpubProblem catch (e) {
        switch (e) {
          case EpubProblem.scanned:
            scans.add(filename);
          case EpubProblem.locked:
            locked.add(filename);
          default:
            bad.add(e.message);
            continue;
        }
      }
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
    if (scans.isNotEmpty)
      '${scans.length == 1 ? EpubProblem.scanned.message : '${scans.length} PDFs are scans, without their text.'} '
          'Your computer can read ${scans.length == 1 ? 'it' : 'them'}.',
    if (locked.isNotEmpty)
      '${locked.length == 1 ? EpubProblem.locked.message : '${locked.length} PDFs are protected in a way that the phone can’t read.'} '
          'Your computer can read ${locked.length == 1 ? 'it' : 'them'}, '
          'unless a password is needed to open ${locked.length == 1 ? 'it' : 'them'}.',
    if (here.length == 1) 'Added ${quoted(here.single)}.',
    if (here.length > 1) 'Added ${here.length} books.',
    if (sent.isNotEmpty) uploads.addedMessage(sent),
    if (bad.length == 1) bad.single,
    if (bad.length > 1) "${bad.length} files can't be added. ${bad.first}",
  ];
  return parts.isEmpty ? null : parts.join(' ');
}

/// Lets the user choose files and adds them ([addBooks]).
Future<String?> pickBooks(
  UploadManager uploads,
  LocalBooks local, {
  bool toComputer = false,
}) async =>
    addBooks(uploads, local, await pickBookFiles(), toComputer: toComputer);

/// Lets the user choose files; none when they went back.
Future<List<BookFile>> pickBookFiles() async => [
  for (final f in await FilePicker.pickFiles(
    type: FileType.custom,
    allowedExtensions: bookExtensions,
  ))
    if (f.path case final path?) (path: path, name: f.name, mime: null),
];
