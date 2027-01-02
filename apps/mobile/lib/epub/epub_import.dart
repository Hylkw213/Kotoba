import 'dart:async';
import 'dart:convert';
import 'dart:io';
import 'dart:isolate';
import 'dart:typed_data';

import 'package:crypto/crypto.dart';
import 'package:path/path.dart' as p;

import 'epub_package.dart';
import 'epub_text.dart';
import 'zip_file.dart';

/// What [importEpub] found out about a book.
class ImportedBook {
  const ImportedBook({
    required this.title,
    required this.authors,
    required this.language,
    required this.words,
    required this.sentences,
    required this.lastRead,
    required this.hasCover,
  });
  final String title;
  final List<String> authors;
  final String? language;
  final int words, sentences;

  /// The number of the last sentence that is read: notes can follow it.
  final int lastRead;
  final bool hasCover;
}

/// Reads [epub] into the folder [into], off the main thread:
///
///     chunks.json, text.json   as the desktop's text is kept
///     cover                    when the book has one
///     images/                  its pictures
///
/// Throws an [EpubProblem], or a [FileSystemException] when the phone is full.
/// A book that gets no further for [patience] is given up on: a page made to
/// be slow could otherwise keep the phone busy for hours.
Future<ImportedBook> importEpub(
  String epub,
  String into, {
  void Function(double)? onProgress,
  Duration patience = const Duration(minutes: 1),
}) async {
  final port = ReceivePort();
  Isolate? worker;
  try {
    worker = await Isolate.spawn(_work, (
      epub,
      into,
      port.sendPort,
    ), onExit: port.sendPort);
    await for (final m in port.timeout(patience)) {
      switch (m) {
        case double():
          onProgress?.call(m);
        case ImportedBook():
          return m;
        case EpubProblem() || FileSystemException():
          throw m as Object;
        default: // ended without an answer
          throw EpubProblem.damaged;
      }
    }
    throw EpubProblem.damaged;
  } on TimeoutException {
    throw EpubProblem.tooBig;
  } finally {
    worker?.kill(priority: Isolate.immediate);
    port.close();
  }
}

void _work((String, String, SendPort) job) {
  final (epub, into, port) = job;
  Object answer;
  try {
    answer = importEpubHere(epub, into, onProgress: port.send);
  } on EpubProblem catch (e) {
    answer = e;
  } on FileSystemException catch (e) {
    answer = e;
  }
  port.send(answer);
}

/// [importEpub] on this thread.
ImportedBook importEpubHere(
  String epub,
  String into, {
  void Function(double)? onProgress,
}) {
  final zip = ZipFile.open(File(epub));
  try {
    final book = EpubPackage(zip);
    final images = Directory(p.join(into, 'images'));
    final text = readEpubText(
      book,
      onProgress: onProgress,
      saveImage: (item, bytes) {
        final kind = imageInfo(bytes);
        // Smaller ones are ornaments, as on the desktop.
        if (kind == null || kind.width < 60 || kind.height < 60) return null;
        final hash = sha256.convert(bytes).toString().substring(0, 24);
        final name = '$hash.${kind.type}';
        images.createSync(recursive: true);
        File(p.join(images.path, name)).writeAsBytesSync(bytes);
        return (name: name, width: kind.width, height: kind.height);
      },
    );
    File(
      p.join(into, 'chunks.json'),
    ).writeAsStringSync(jsonEncode([for (final c in text.chunks) c.toJson()]));
    File(
      p.join(into, 'text.json'),
    ).writeAsStringSync(jsonEncode(text.book.toJson()));
    return ImportedBook(
      title: book.title,
      authors: book.authors,
      language: book.language,
      words: text.words,
      sentences: text.book.sentences.length,
      lastRead: text.lastRead,
      hasCover: _saveCover(book, into),
    );
  } on EpubProblem {
    rethrow;
  } on FileSystemException {
    rethrow;
  } catch (_) {
    throw EpubProblem.damaged;
  } finally {
    zip.close();
  }
}

bool _saveCover(EpubPackage book, String into) {
  final item = book.cover;
  if (item == null) return false;
  try {
    final bytes = book.zip.read(item.path, limit: 20 << 20);
    if (bytes == null || imageInfo(bytes) == null) return false;
    File(p.join(into, 'cover')).writeAsBytesSync(bytes);
    return true;
  } on EpubProblem {
    return false;
  }
}

/// The type and size of a picture, from its first bytes; null for anything
/// that isn't a JPEG, PNG, GIF or WebP.
({String type, int width, int height})? imageInfo(Uint8List b) {
  if (b.length < 30) return null;
  final d = ByteData.sublistView(b);
  final head = latin1.decode(Uint8List.sublistView(b, 0, 16));
  if (head.startsWith('\x89PNG')) {
    return (type: 'png', width: d.getUint32(16), height: d.getUint32(20));
  }
  if (head.startsWith('GIF8')) {
    return (
      type: 'gif',
      width: d.getUint16(6, Endian.little),
      height: d.getUint16(8, Endian.little),
    );
  }
  if (head.startsWith('RIFF') && head.startsWith('WEBPVP8', 8)) {
    final (w, h) = switch (head[15]) {
      'X' => (
        1 + (d.getUint32(24, Endian.little) & 0xFFFFFF),
        1 + (d.getUint32(26, Endian.little) >> 8),
      ),
      'L' => (
        1 + (d.getUint32(21, Endian.little) & 0x3FFF),
        1 + (d.getUint32(21, Endian.little) >> 14 & 0x3FFF),
      ),
      _ => (
        d.getUint16(26, Endian.little) & 0x3FFF,
        d.getUint16(28, Endian.little) & 0x3FFF,
      ),
    };
    return (type: 'webp', width: w, height: h);
  }
  if (b[0] != 0xFF || b[1] != 0xD8) return null;
  for (var i = 2; i + 9 < b.length;) {
    if (b[i] != 0xFF) return null;
    final m = b[i + 1];
    if (m == 0xFF) {
      i++;
    } else if (m >= 0xC0 && m <= 0xCF && m != 0xC4 && m != 0xC8 && m != 0xCC) {
      return (
        type: 'jpg',
        width: d.getUint16(i + 7),
        height: d.getUint16(i + 5),
      );
    } else {
      i += 2 + d.getUint16(i + 2);
    }
  }
  return null;
}
