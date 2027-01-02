import 'dart:convert';
import 'dart:io';
import 'dart:math' as math;
import 'dart:typed_data';

/// Why a book can't be added. [message] is for the user.
class EpubProblem implements Exception {
  const EpubProblem(this.message);
  final String message;

  static const damaged = EpubProblem('This book is damaged and can’t be read.');
  static const notEpub = EpubProblem('This file is no EPUB.');
  static const protected = EpubProblem(
    'This book is copy-protected (DRM), so Kotoba can’t read it.',
  );
  static const tooBig = EpubProblem('This book is too big for the phone.');
  static const noText = EpubProblem('There is no text in this book.');
  static const oldEncoding = EpubProblem(
    'This book is in an older text encoding that only the computer can read.',
  );
  static const notPdf = EpubProblem('This file is no PDF.');

  /// A PDF of pictures of pages: only the computer reads those (OCR).
  static const scanned = EpubProblem(
    'This PDF is a scan: pictures of its pages, without their text.',
  );

  /// A PDF that is encrypted. Mostly it opens without a password and only
  /// limits printing or copying, which the computer reads.
  static const locked = EpubProblem(
    'This PDF is protected in a way that the phone can’t read.',
  );

  @override
  String toString() => 'EpubProblem($message)';
}

class _Entry {
  const _Entry(this.method, this.flags, this.packed, this.size, this.offset);
  final int method, flags, packed, size, offset;
}

/// Reads files out of a zip, one at a time and never to disk. The zip is
/// untrusted: sizes are counted while unpacking, whatever its headers say.
class ZipFile {
  ZipFile._(this._file, this._entries, this._length);

  final RandomAccessFile _file;
  final Map<String, _Entry> _entries;
  final int _length;

  static const maxFile = 300 << 20;
  static const maxEntry = 64 << 20;
  static const maxTotal = 512 << 20;
  static const maxEntries = 50000;
  int _unpacked = 0;

  Iterable<String> get names => _entries.keys;
  bool has(String name) => _entries.containsKey(name);

  static ZipFile open(File file) {
    final f = file.openSync();
    try {
      final length = f.lengthSync();
      if (length > maxFile) throw EpubProblem.tooBig;
      return ZipFile._(f, _directory(f, length), length);
    } catch (_) {
      f.closeSync();
      rethrow;
    }
  }

  void close() => _file.closeSync();

  static Uint8List _at(RandomAccessFile f, int offset, int n) {
    f.setPositionSync(offset);
    final b = f.readSync(n);
    if (b.length != n) throw EpubProblem.damaged;
    return b;
  }

  static Map<String, _Entry> _directory(RandomAccessFile f, int length) {
    if (length < 22) throw EpubProblem.notEpub;
    // The end record is last, but for a comment of at most 64 KB.
    final n = math.min(length, 22 + 0xFFFF);
    final tail = ByteData.sublistView(_at(f, length - n, n));
    var end = n - 22;
    while (end >= 0 && tail.getUint32(end, Endian.little) != 0x06054b50) {
      end--;
    }
    if (end < 0) {
      final head = _at(f, 0, 4);
      throw head[0] == 0x50 && head[1] == 0x4B
          ? EpubProblem.damaged
          : EpubProblem.notEpub;
    }
    final count = tail.getUint16(end + 10, Endian.little);
    final size = tail.getUint32(end + 12, Endian.little);
    final offset = tail.getUint32(end + 16, Endian.little);
    if (count > maxEntries) throw EpubProblem.tooBig;
    if (offset + size > length) throw EpubProblem.damaged;
    final bytes = _at(f, offset, size);
    final d = ByteData.sublistView(bytes);
    final out = <String, _Entry>{};
    var p = 0;
    for (var i = 0; i < count; i++) {
      if (p + 46 > size || d.getUint32(p, Endian.little) != 0x02014b50) {
        throw EpubProblem.damaged;
      }
      int u16(int at) => d.getUint16(p + at, Endian.little);
      int u32(int at) => d.getUint32(p + at, Endian.little);
      final nameEnd = p + 46 + u16(28);
      if (nameEnd > size) throw EpubProblem.damaged;
      final name = utf8.decode(
        Uint8List.sublistView(bytes, p + 46, nameEnd),
        allowMalformed: true,
      );
      if (!name.endsWith('/')) {
        out.putIfAbsent(
          name,
          () => _Entry(u16(10), u16(8), u32(20), u32(24), u32(42)),
        );
      }
      p = nameEnd + u16(30) + u16(32);
    }
    return out;
  }

  /// The contents of [name]; null when it isn't there.
  Uint8List? read(String name, {int limit = maxEntry}) {
    final e = _entries[name];
    if (e == null) return null;
    if (e.flags & 1 != 0) throw EpubProblem.protected;
    limit = math.min(limit, maxTotal - _unpacked);
    if (e.size > limit) throw EpubProblem.tooBig;
    if (e.offset + 30 > _length) throw EpubProblem.damaged;
    final head = ByteData.sublistView(_at(_file, e.offset, 30));
    if (head.getUint32(0, Endian.little) != 0x04034b50) {
      throw EpubProblem.damaged;
    }
    final from =
        e.offset +
        30 +
        head.getUint16(26, Endian.little) +
        head.getUint16(28, Endian.little);
    if (from + e.packed > _length) throw EpubProblem.damaged;
    final Uint8List out;
    if (e.method == 0) {
      out = _at(_file, from, e.packed);
    } else if (e.method == 8) {
      final sink = _Limited(limit);
      try {
        final z = ZLibDecoder(raw: true).startChunkedConversion(sink);
        _file.setPositionSync(from);
        for (var left = e.packed; left > 0;) {
          final b = _file.readSync(math.min(left, 32 << 10));
          if (b.isEmpty) throw EpubProblem.damaged;
          z.add(b);
          left -= b.length;
        }
        z.close();
      } on EpubProblem {
        rethrow;
      } catch (_) {
        throw EpubProblem.damaged;
      }
      out = sink.bytes.takeBytes();
    } else {
      throw EpubProblem.damaged;
    }
    if (out.length != e.size) throw EpubProblem.damaged;
    _unpacked += out.length;
    return out;
  }
}

class _Limited implements Sink<List<int>> {
  _Limited(this.limit);
  final int limit;
  final bytes = BytesBuilder(copy: false);

  @override
  void add(List<int> data) {
    if (bytes.length + data.length > limit) throw EpubProblem.tooBig;
    bytes.add(data);
  }

  @override
  void close() {}
}
