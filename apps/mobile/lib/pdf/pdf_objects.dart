import 'dart:convert';
import 'dart:io';
import 'dart:typed_data';

import '../epub/zip_file.dart' show EpubProblem;

/// The objects of a PDF file (ISO 32000), read from bytes that are not
/// trusted: every size is checked, every loop is bounded, and a damaged
/// cross-reference table is rebuilt from the objects themselves.
///
/// Values are Dart values: null, bool, num, [PdfName], [PdfString],
/// `List<Object?>`, [PdfDict], [PdfStream] and [PdfRef].
class PdfName {
  const PdfName(this.name);
  final String name;
  @override
  bool operator ==(Object other) => other is PdfName && other.name == name;
  @override
  int get hashCode => name.hashCode;
  @override
  String toString() => '/$name';
}

class PdfString {
  const PdfString(this.bytes);
  final Uint8List bytes;

  /// As a text string (titles, outline entries): UTF-16 with its mark,
  /// UTF-8 with its mark, else PDFDocEncoding (Latin-1 near enough).
  String get text {
    final b = bytes;
    if (b.length >= 2 && b[0] == 0xFE && b[1] == 0xFF) {
      final units = <int>[
        for (var i = 2; i + 1 < b.length; i += 2) b[i] << 8 | b[i + 1],
      ];
      return String.fromCharCodes(units);
    }
    if (b.length >= 3 && b[0] == 0xEF && b[1] == 0xBB && b[2] == 0xBF) {
      return utf8.decode(b.sublist(3), allowMalformed: true);
    }
    return latin1.decode(b);
  }

  @override
  String toString() => '($text)';
}

class PdfRef {
  const PdfRef(this.num, this.gen);
  final int num, gen;
  @override
  bool operator ==(Object other) =>
      other is PdfRef && other.num == num && other.gen == gen;
  @override
  int get hashCode => Object.hash(num, gen);
}

class PdfDict {
  PdfDict(this.map);
  final Map<String, Object?> map;
  Object? operator [](String key) => map[key];
  bool has(String key) => map.containsKey(key);
}

class PdfStream {
  PdfStream(this.dict, this.raw);
  final PdfDict dict;
  final Uint8List raw;
}

/// What the content of a stream is when it can't be decoded (an image
/// codec, say): nothing to read.
final _none = Uint8List(0);

bool _isSpace(int c) =>
    c == 0x20 || c == 0x0A || c == 0x0D || c == 0x09 || c == 0x0C || c == 0;
bool _isDelimiter(int c) =>
    c == 0x28 || // (
    c == 0x29 ||
    c == 0x3C || // <
    c == 0x3E ||
    c == 0x5B || // [
    c == 0x5D ||
    c == 0x7B || // {
    c == 0x7D ||
    c == 0x2F || // /
    c == 0x25; // %
bool _isRegular(int c) => !_isSpace(c) && !_isDelimiter(c);

/// An operator in a content stream (`Tj`), or a keyword (`obj`, `R`).
class PdfKeyword {
  const PdfKeyword(this.word);
  final String word;
  @override
  String toString() => word;
}

/// Reads tokens and objects from [b], from [pos] on.
class PdfLexer {
  PdfLexer(this.b, [this.pos = 0]);
  final Uint8List b;
  int pos;

  static const _maxDepth = 64;

  void skipSpace() {
    while (pos < b.length) {
      final c = b[pos];
      if (_isSpace(c)) {
        pos++;
      } else if (c == 0x25) {
        while (pos < b.length && b[pos] != 0x0A && b[pos] != 0x0D) {
          pos++;
        }
      } else {
        return;
      }
    }
  }

  bool get atEnd {
    skipSpace();
    return pos >= b.length;
  }

  /// The next object, or a [PdfKeyword]; null at the end, or for `null`.
  /// `n g R` becomes a [PdfRef] when [refs] is set (not in content streams).
  Object? next({bool refs = true, int depth = 0}) {
    if (depth > _maxDepth) throw EpubProblem.damaged;
    skipSpace();
    if (pos >= b.length) return null;
    final c = b[pos];
    switch (c) {
      case 0x2F: // /Name
        pos++;
        final start = pos;
        while (pos < b.length && _isRegular(b[pos])) {
          pos++;
        }
        return PdfName(_name(b, start, pos));
      case 0x28: // (string)
        return PdfString(_literal());
      case 0x3C: // <hex> or <<dict>>
        if (pos + 1 < b.length && b[pos + 1] == 0x3C) {
          pos += 2;
          return _dict(refs, depth);
        }
        return PdfString(_hex());
      case 0x5B: // [
        pos++;
        final out = <Object?>[];
        while (true) {
          skipSpace();
          if (pos >= b.length) return out;
          if (b[pos] == 0x5D) {
            pos++;
            return refs ? _refs(out) : out;
          }
          final v = next(refs: false, depth: depth + 1);
          if (v is PdfKeyword && v.word != 'R' && v.word != 'null') {
            if (v.word == 'true' || v.word == 'false') {
              out.add(v.word == 'true');
              continue;
            }
            // Something that has no place in an array: give up on it.
            return refs ? _refs(out) : out;
          }
          out.add(v is PdfKeyword && v.word == 'null' ? null : v);
        }
      case 0x5D || 0x3E || 0x29 || 0x7B || 0x7D:
        pos++;
        return PdfKeyword(String.fromCharCode(c));
    }
    final start = pos;
    while (pos < b.length && _isRegular(b[pos])) {
      pos++;
    }
    if (pos == start) {
      pos++;
      return next(refs: refs, depth: depth);
    }
    final word = latin1.decode(Uint8List.sublistView(b, start, pos));
    final n = num.tryParse(word);
    if (n != null) {
      if (refs && n is int && n >= 0) {
        // n g R
        final save = pos;
        final g = _peekInt();
        if (g != null) {
          skipSpace();
          if (pos < b.length &&
              b[pos] == 0x52 /* R */ &&
              (pos + 1 >= b.length || !_isRegular(b[pos + 1]))) {
            pos++;
            return PdfRef(n, g);
          }
        }
        pos = save;
      }
      return n;
    }
    switch (word) {
      case 'true':
        return true;
      case 'false':
        return false;
      case 'null':
        return null;
    }
    return PdfKeyword(word);
  }

  int? _peekInt() {
    skipSpace();
    final start = pos;
    while (pos < b.length && b[pos] >= 0x30 && b[pos] <= 0x39) {
      pos++;
    }
    if (pos == start || (pos < b.length && _isRegular(b[pos]))) {
      pos = start;
      return null;
    }
    return int.parse(latin1.decode(Uint8List.sublistView(b, start, pos)));
  }

  /// Arrays in content streams have no references; elsewhere `1 0 R`
  /// inside one is read here.
  static List<Object?> _refs(List<Object?> items) {
    final out = <Object?>[];
    for (var i = 0; i < items.length; i++) {
      final a = items[i];
      if (a is int &&
          i + 2 < items.length &&
          items[i + 1] is int &&
          items[i + 2] is PdfKeyword &&
          (items[i + 2] as PdfKeyword).word == 'R') {
        out.add(PdfRef(a, items[i + 1] as int));
        i += 2;
      } else {
        out.add(a);
      }
    }
    return out;
  }

  PdfDict _dict(bool refs, int depth) {
    final map = <String, Object?>{};
    while (true) {
      skipSpace();
      if (pos >= b.length) return PdfDict(map);
      if (b[pos] == 0x3E) {
        pos += pos + 1 < b.length && b[pos + 1] == 0x3E ? 2 : 1;
        return PdfDict(map);
      }
      final k = next(refs: refs, depth: depth + 1);
      if (k is! PdfName) {
        if (k == null && pos >= b.length) return PdfDict(map);
        continue; // junk where a key should be
      }
      skipSpace();
      if (pos < b.length && b[pos] == 0x3E) {
        map[k.name] = null;
        continue;
      }
      final v = next(refs: refs, depth: depth + 1);
      map[k.name] = v is PdfKeyword ? null : v;
    }
  }

  Uint8List _literal() {
    pos++; // (
    final out = BytesBuilder(copy: false);
    var depth = 1;
    while (pos < b.length) {
      final c = b[pos++];
      if (c == 0x5C) {
        if (pos >= b.length) break;
        final e = b[pos++];
        switch (e) {
          case 0x6E:
            out.addByte(0x0A);
          case 0x72:
            out.addByte(0x0D);
          case 0x74:
            out.addByte(0x09);
          case 0x62:
            out.addByte(0x08);
          case 0x66:
            out.addByte(0x0C);
          case 0x0D:
            if (pos < b.length && b[pos] == 0x0A) pos++;
          case 0x0A:
            break;
          default:
            if (e >= 0x30 && e <= 0x37) {
              var v = e - 0x30;
              for (var i = 0; i < 2 && pos < b.length; i++) {
                final d = b[pos];
                if (d < 0x30 || d > 0x37) break;
                v = v * 8 + d - 0x30;
                pos++;
              }
              out.addByte(v & 0xFF);
            } else {
              out.addByte(e);
            }
        }
      } else if (c == 0x28) {
        depth++;
        out.addByte(c);
      } else if (c == 0x29) {
        if (--depth == 0) break;
        out.addByte(c);
      } else {
        out.addByte(c);
      }
    }
    return out.takeBytes();
  }

  Uint8List _hex() {
    pos++; // <
    final out = BytesBuilder(copy: false);
    int? high;
    while (pos < b.length) {
      final c = b[pos++];
      if (c == 0x3E) break;
      final v = _hexValue(c);
      if (v == null) continue;
      if (high == null) {
        high = v;
      } else {
        out.addByte(high << 4 | v);
        high = null;
      }
    }
    if (high != null) out.addByte(high << 4);
    return out.takeBytes();
  }
}

int? _hexValue(int c) {
  if (c >= 0x30 && c <= 0x39) return c - 0x30;
  if (c >= 0x41 && c <= 0x46) return c - 0x37;
  if (c >= 0x61 && c <= 0x66) return c - 0x57;
  return null;
}

/// A name, with its `#xx` escapes.
String _name(Uint8List b, int start, int end) {
  final out = BytesBuilder(copy: false);
  for (var i = start; i < end; i++) {
    final c = b[i];
    if (c == 0x23 && i + 2 < end) {
      final h = _hexValue(b[i + 1]), l = _hexValue(b[i + 2]);
      if (h != null && l != null) {
        out.addByte(h << 4 | l);
        i += 2;
        continue;
      }
    }
    out.addByte(c);
  }
  return utf8.decode(out.takeBytes(), allowMalformed: true);
}

/// A PDF file: its objects, found through the cross-reference table (or
/// by a scan of the file when that is damaged).
class PdfDocument {
  PdfDocument._(this.bytes);

  final Uint8List bytes;
  final _offsets = <int, int>{}; // object number -> byte offset
  final _inStreams = <int, (int, int)>{}; // number -> (stream object, index)
  final _cache = <int, Object?>{};
  final _streams = <int, List<(int, int)>>{}; // object stream -> its index
  late PdfDict trailer;

  static const maxFile = 300 << 20;
  static const maxStream = 64 << 20;
  static const maxDecoded = 512 << 20;
  int _decoded = 0;

  static PdfDocument open(Uint8List bytes) {
    if (bytes.length > maxFile) throw EpubProblem.tooBig;
    final head = latin1.decode(
      Uint8List.sublistView(
        bytes,
        0,
        bytes.length < 1024 ? bytes.length : 1024,
      ),
    );
    if (!head.contains('%PDF-')) throw EpubProblem.notPdf;
    final doc = PdfDocument._(bytes);
    var ok = false;
    try {
      ok = doc._readXref();
    } on EpubProblem {
      rethrow;
    } catch (_) {
      ok = false;
    }
    if (!ok || doc.root == null) doc._scan();
    if (doc.trailer['Encrypt'] != null) throw EpubProblem.protected;
    if (doc.root == null) throw EpubProblem.damaged;
    return doc;
  }

  PdfDict? get root {
    final r = get(trailer['Root']);
    return r is PdfDict ? r : null;
  }

  PdfDict? get info =>
      get(trailer['Info']) is PdfDict ? get(trailer['Info']) as PdfDict : null;

  // ---- the cross-reference table ----------------------------------------

  bool _readXref() {
    final tail = latin1.decode(
      Uint8List.sublistView(
        bytes,
        bytes.length > 2048 ? bytes.length - 2048 : 0,
      ),
    );
    final at = tail.lastIndexOf('startxref');
    if (at < 0) return false;
    var offset = int.tryParse(
      RegExp(r'\d+').firstMatch(tail.substring(at + 9))?.group(0) ?? '',
    );
    PdfDict? first;
    final seen = <int>{};
    while (offset != null && offset > 0 && offset < bytes.length) {
      if (!seen.add(offset) || seen.length > 100) break;
      final lex = PdfLexer(bytes, offset);
      lex.skipSpace();
      PdfDict? t;
      if (_startsWith(lex.pos, 'xref')) {
        lex.pos += 4;
        t = _table(lex);
      } else {
        t = _xrefStream(lex);
      }
      if (t == null) return false;
      first ??= t;
      // A hybrid file: its stream part too.
      if (t['XRefStm'] case final int s) {
        final x = _xrefStream(PdfLexer(bytes, s));
        if (x == null) return false;
      }
      offset = t['Prev'] is int ? t['Prev'] as int : null;
    }
    if (first == null) return false;
    trailer = first;
    return true;
  }

  bool _startsWith(int at, String word) {
    if (at + word.length > bytes.length) return false;
    for (var i = 0; i < word.length; i++) {
      if (bytes[at + i] != word.codeUnitAt(i)) return false;
    }
    return true;
  }

  PdfDict? _table(PdfLexer lex) {
    while (true) {
      final a = lex.next(refs: false);
      if (a is PdfKeyword && a.word == 'trailer') {
        final t = lex.next();
        return t is PdfDict ? t : null;
      }
      final n = lex.next(refs: false);
      if (a is! int || n is! int || n < 0 || n > 10000000) return null;
      for (var i = 0; i < n; i++) {
        final off = lex.next(refs: false);
        lex.next(refs: false); // generation
        final kind = lex.next(refs: false);
        if (off is! int || kind is! PdfKeyword) return null;
        final id = a + i;
        // The newest section is read first: it wins.
        if (kind.word == 'n' &&
            !_offsets.containsKey(id) &&
            !_inStreams.containsKey(id)) {
          _offsets[id] = off;
        } else if (kind.word == 'f') {
          _offsets.putIfAbsent(id, () => -1);
        }
      }
    }
  }

  PdfDict? _xrefStream(PdfLexer lex) {
    final obj = _objectAt(lex.pos);
    if (obj is! PdfStream) return null;
    final d = obj.dict;
    final w = d['W'];
    if (w is! List || w.length < 3 || w.any((x) => x is! int)) return null;
    final widths = [for (final x in w) x as int];
    if (widths.any((x) => x < 0 || x > 8)) return null;
    final data = decode(obj);
    final index = d['Index'] is List
        ? [for (final x in d['Index'] as List) x is int ? x : 0]
        : [0, d['Size'] is int ? d['Size'] as int : 0];
    final row = widths[0] + widths[1] + widths[2];
    if (row == 0) return null;
    var p = 0;
    int field(int n, int def) {
      if (n == 0) return def;
      var v = 0;
      for (var i = 0; i < n; i++) {
        v = v << 8 | data[p++];
      }
      return v;
    }

    for (var s = 0; s + 1 < index.length; s += 2) {
      for (var i = 0; i < index[s + 1]; i++) {
        if (p + row > data.length) return d;
        final id = index[s] + i;
        final type = field(widths[0], 1);
        final a = field(widths[1], 0);
        final b = field(widths[2], 0);
        if (_offsets.containsKey(id) || _inStreams.containsKey(id)) continue;
        switch (type) {
          case 0:
            _offsets[id] = -1;
          case 1:
            _offsets[id] = a;
          case 2:
            _inStreams[id] = (a, b);
        }
      }
    }
    return d;
  }

  /// The cross-reference table is gone or wrong: every `n g obj` in the
  /// file, the last of each number winning, as a reader would write them.
  void _scan() {
    _offsets.clear();
    _inStreams.clear();
    _cache.clear();
    final text = latin1.decode(bytes);
    for (final m in RegExp(r'(\d+)\s+(\d+)\s+obj\b').allMatches(text)) {
      if (m.start > 0 && _isRegular(bytes[m.start - 1])) continue;
      _offsets[int.parse(m.group(1)!)] = m.start;
    }
    PdfDict? t;
    for (final m in RegExp(r'trailer\s*<<').allMatches(text)) {
      final v = PdfLexer(bytes, m.start + 7).next();
      if (v is PdfDict && v['Root'] != null) t = v;
    }
    if (t == null) {
      // Cross-reference streams carry the trailer; else find the catalog.
      for (final id in _offsets.keys.toList()) {
        final o = get(PdfRef(id, 0));
        if (o is PdfStream && o.dict['Root'] != null) t = o.dict;
        if (t == null && o is PdfDict && _isName(o['Type'], 'Catalog')) {
          t = PdfDict({'Root': PdfRef(id, 0)});
        }
        if (o is PdfStream && _isName(o.dict['Type'], 'ObjStm')) {
          for (final (n, _) in _objStmIndex(id, o)) {
            _inStreams.putIfAbsent(n, () => (id, -1));
          }
        }
      }
      if (t == null) {
        for (final MapEntry(key: n, value: (s, _))
            in _inStreams.entries.toList()) {
          final o = get(PdfRef(n, 0));
          if (o is PdfDict && _isName(o['Type'], 'Catalog')) {
            t = PdfDict({'Root': PdfRef(n, 0)});
            break;
          }
          if (s < 0) break;
        }
      }
    }
    trailer = t ?? PdfDict({});
  }

  // ---- objects ------------------------------------------------------------

  /// [v] itself, or what it refers to.
  Object? get(Object? v, [int depth = 0]) {
    if (v is! PdfRef) return v;
    if (depth > 16) return null;
    if (_cache.containsKey(v.num)) return _cache[v.num];
    _cache[v.num] = null; // a loop reads as nothing
    Object? out;
    try {
      final off = _offsets[v.num];
      if (off != null && off >= 0) {
        out = _objectAt(off);
      } else if (_inStreams[v.num] case (final s, final i)) {
        out = _fromObjectStream(s, i, v.num);
      }
    } on EpubProblem {
      rethrow;
    } catch (_) {
      out = null;
    }
    out = out is PdfRef ? get(out, depth + 1) : out;
    _cache[v.num] = out;
    return out;
  }

  Object? _objectAt(int offset) {
    if (offset < 0 || offset >= bytes.length) return null;
    final lex = PdfLexer(bytes, offset);
    final n = lex.next(refs: false);
    final g = lex.next(refs: false);
    final kw = lex.next(refs: false);
    if (n is! int || g is! int || kw is! PdfKeyword || kw.word != 'obj') {
      return null;
    }
    final v = lex.next();
    if (v is! PdfDict) return v is PdfKeyword ? null : v;
    lex.skipSpace();
    if (!_startsWith(lex.pos, 'stream')) return v;
    var start = lex.pos + 6;
    if (start < bytes.length && bytes[start] == 0x0D) start++;
    if (start < bytes.length && bytes[start] == 0x0A) start++;
    final length = v['Length'] is PdfRef ? get(v['Length']) : v['Length'];
    var end = length is int ? start + length : -1;
    if (end < start || end > bytes.length || !_endsStream(end)) {
      end = _findEndstream(start);
    }
    if (end - start > maxStream) throw EpubProblem.tooBig;
    return PdfStream(v, Uint8List.sublistView(bytes, start, end));
  }

  bool _endsStream(int at) {
    var p = at;
    while (p < bytes.length && _isSpace(bytes[p])) {
      p++;
    }
    return _startsWith(p, 'endstream');
  }

  int _findEndstream(int from) {
    const word = 'endstream';
    for (var i = from; i + word.length <= bytes.length; i++) {
      if (bytes[i] == 0x65 && _startsWith(i, word)) {
        var end = i;
        if (end > from && bytes[end - 1] == 0x0A) end--;
        if (end > from && bytes[end - 1] == 0x0D) end--;
        return end;
      }
    }
    return bytes.length;
  }

  List<(int, int)> _objStmIndex(int s, PdfStream stm) =>
      _streams.putIfAbsent(s, () {
        final n = stm.dict['N'];
        final data = decode(stm);
        final lex = PdfLexer(data);
        final out = <(int, int)>[];
        for (var i = 0; i < (n is int ? n : 0) && i < 1000000; i++) {
          final id = lex.next(refs: false), off = lex.next(refs: false);
          if (id is! int || off is! int) break;
          out.add((id, off));
        }
        return out;
      });

  Object? _fromObjectStream(int s, int index, int id) {
    final stm = get(PdfRef(s, 0));
    if (stm is! PdfStream) return null;
    final first = stm.dict['First'];
    if (first is! int) return null;
    final list = _objStmIndex(s, stm);
    final at = index >= 0 && index < list.length && list[index].$1 == id
        ? list[index].$2
        : list.where((e) => e.$1 == id).firstOrNull?.$2;
    if (at == null) return null;
    final data = decode(stm);
    if (first + at >= data.length) return null;
    return PdfLexer(data, first + at).next();
  }

  // ---- streams ------------------------------------------------------------

  /// The decoded bytes of [s]; empty when its filter is one for pictures.
  Uint8List decode(PdfStream s) {
    var data = s.raw;
    final f = get(s.dict['Filter']);
    final filters = f is List ? [for (final x in f) get(x)] : [f];
    final p = get(s.dict['DecodeParms'] ?? s.dict['DP']);
    final params = p is List ? [for (final x in p) get(x)] : [p];
    for (var i = 0; i < filters.length; i++) {
      final name = filters[i];
      if (name == null) continue;
      if (name is! PdfName) return _none;
      final parm = i < params.length && params[i] is PdfDict
          ? params[i] as PdfDict
          : null;
      data = switch (name.name) {
        'FlateDecode' || 'Fl' => _predict(_inflate(data), parm),
        'LZWDecode' || 'LZW' => _predict(_lzw(data, parm), parm),
        'ASCIIHexDecode' ||
        'AHx' => PdfLexer(Uint8List.fromList([0x3C, ...data, 0x3E]))._hex(),
        'ASCII85Decode' || 'A85' => _ascii85(data),
        'RunLengthDecode' || 'RL' => _runLength(data),
        _ => _none, // pictures: DCT, JPX, CCITT, JBIG2
      };
      _decoded += data.length;
      if (data.length > maxStream || _decoded > maxDecoded) {
        throw EpubProblem.tooBig;
      }
    }
    return data;
  }

  /// Unpacks as much as there is: a stream cut short still gives its
  /// first part.
  static Uint8List _inflate(Uint8List data) {
    final out = BytesBuilder(copy: false);
    final sink = ByteConversionSink.withCallback((b) => out.add(b));
    final conv = ZLibDecoder().startChunkedConversion(
      _Counting(sink, maxStream),
    );
    try {
      conv.add(data);
      conv.close();
    } on EpubProblem {
      rethrow;
    } catch (_) {
      // Damaged or cut short: what came out so far.
    }
    return out.takeBytes();
  }

  static Uint8List _predict(Uint8List data, PdfDict? parm) {
    final predictor = parm?['Predictor'];
    if (predictor is! int || predictor < 10) return data;
    final colors = parm?['Colors'] is int ? parm!['Colors'] as int : 1;
    final bits = parm?['BitsPerComponent'] is int
        ? parm!['BitsPerComponent'] as int
        : 8;
    final columns = parm?['Columns'] is int ? parm!['Columns'] as int : 1;
    final bpp = ((colors * bits + 7) ~/ 8).clamp(1, 16);
    final rowLen = (colors * bits * columns + 7) ~/ 8;
    if (rowLen <= 0 || rowLen > 1 << 20) return _none;
    final out = BytesBuilder(copy: false);
    var prev = Uint8List(rowLen);
    for (var p = 0; p + 1 + rowLen <= data.length; p += 1 + rowLen) {
      final type = data[p];
      final row = Uint8List.fromList(
        Uint8List.sublistView(data, p + 1, p + 1 + rowLen),
      );
      for (var i = 0; i < rowLen; i++) {
        final left = i >= bpp ? row[i - bpp] : 0;
        final up = prev[i];
        final upLeft = i >= bpp ? prev[i - bpp] : 0;
        row[i] = switch (type) {
          1 => row[i] + left,
          2 => row[i] + up,
          3 => row[i] + ((left + up) >> 1),
          4 => row[i] + _paeth(left, up, upLeft),
          _ => row[i],
        };
      }
      out.add(row);
      prev = row;
    }
    return out.takeBytes();
  }

  static int _paeth(int a, int b, int c) {
    final p = a + b - c;
    final pa = (p - a).abs(), pb = (p - b).abs(), pc = (p - c).abs();
    if (pa <= pb && pa <= pc) return a;
    return pb <= pc ? b : c;
  }

  static Uint8List _lzw(Uint8List data, PdfDict? parm) {
    final early = parm?['EarlyChange'] is int ? parm!['EarlyChange'] as int : 1;
    final out = BytesBuilder(copy: false);
    var dict = <List<int>>[
      for (var i = 0; i < 256; i++) [i],
      [],
      [],
    ];
    var width = 9;
    List<int>? prev;
    var bitPos = 0;
    final total = data.length * 8;
    while (bitPos + width <= total) {
      var code = 0;
      for (var i = 0; i < width; i++) {
        final bit = data[(bitPos + i) >> 3] >> (7 - ((bitPos + i) & 7)) & 1;
        code = code << 1 | bit;
      }
      bitPos += width;
      if (code == 256) {
        dict = dict.sublist(0, 258);
        width = 9;
        prev = null;
        continue;
      }
      if (code == 257) break;
      List<int> entry;
      if (code < dict.length) {
        entry = dict[code];
        if (prev != null) dict.add([...prev, entry[0]]);
      } else if (prev != null && code == dict.length) {
        entry = [...prev, prev[0]];
        dict.add(entry);
      } else {
        break;
      }
      out.add(entry);
      if (out.length > maxStream) throw EpubProblem.tooBig;
      prev = entry;
      final next = dict.length + early;
      if (next >= 4096) {
        width = 12;
      } else if (next >= 2048) {
        width = 12;
      } else if (next >= 1024) {
        width = 11;
      } else if (next >= 512) {
        width = 10;
      }
    }
    return out.takeBytes();
  }

  static Uint8List _ascii85(Uint8List data) {
    final out = BytesBuilder(copy: false);
    final group = <int>[];
    for (final c in data) {
      if (c == 0x7E) break; // ~>
      if (_isSpace(c)) continue;
      if (c == 0x7A && group.isEmpty) {
        out.add(const [0, 0, 0, 0]);
        continue;
      }
      if (c < 0x21 || c > 0x75) continue;
      group.add(c - 0x21);
      if (group.length == 5) {
        var v = 0;
        for (final g in group) {
          v = v * 85 + g;
        }
        out.add([v >> 24 & 0xFF, v >> 16 & 0xFF, v >> 8 & 0xFF, v & 0xFF]);
        group.clear();
      }
    }
    if (group.length > 1) {
      final n = group.length;
      while (group.length < 5) {
        group.add(84);
      }
      var v = 0;
      for (final g in group) {
        v = v * 85 + g;
      }
      final bytes = [v >> 24 & 0xFF, v >> 16 & 0xFF, v >> 8 & 0xFF, v & 0xFF];
      out.add(bytes.sublist(0, n - 1));
    }
    return out.takeBytes();
  }

  static Uint8List _runLength(Uint8List data) {
    final out = BytesBuilder(copy: false);
    var i = 0;
    while (i < data.length) {
      final n = data[i++];
      if (n == 128) break;
      if (n < 128) {
        final end = i + n + 1 > data.length ? data.length : i + n + 1;
        out.add(Uint8List.sublistView(data, i, end));
        i = end;
      } else if (i < data.length) {
        out.add(List.filled(257 - n, data[i++]));
      }
      if (out.length > maxStream) throw EpubProblem.tooBig;
    }
    return out.takeBytes();
  }

  // ---- pages --------------------------------------------------------------

  /// The page objects in order, each with what it inherits from above.
  late final List<PdfPage> pages = _pages();

  List<PdfPage> _pages() {
    final out = <PdfPage>[];
    final seen = <Object>{};
    void walk(Object? node, Map<String, Object?> inherited, int depth) {
      if (depth > 64 || out.length > 20000) return;
      if (node is PdfRef && !seen.add(node)) return;
      final d = get(node);
      if (d is! PdfDict) return;
      final here = {
        ...inherited,
        for (final k in const ['Resources', 'MediaBox', 'CropBox', 'Rotate'])
          if (d[k] != null) k: d[k],
      };
      final kids = get(d['Kids']);
      if (kids is List && !_isName(d['Type'], 'Page')) {
        for (final k in kids) {
          walk(k, here, depth + 1);
        }
        return;
      }
      out.add(PdfPage(this, d, node is PdfRef ? node : null, here));
    }

    walk(root?['Pages'], const {}, 0);
    return out;
  }
}

bool _isName(Object? v, String name) => v is PdfName && v.name == name;

class PdfPage {
  PdfPage(this.doc, this.dict, this.ref, this.inherited);
  final PdfDocument doc;
  final PdfDict dict;
  final PdfRef? ref;
  final Map<String, Object?> inherited;

  PdfDict? get resources {
    final r = doc.get(inherited['Resources']);
    return r is PdfDict ? r : null;
  }

  /// [x0, y0, x1, y1] of the page.
  List<double> get box {
    final b = doc.get(inherited['CropBox'] ?? inherited['MediaBox']);
    if (b is List && b.length == 4) {
      final v = [for (final x in b) (doc.get(x) as num? ?? 0).toDouble()];
      return [
        v[0] < v[2] ? v[0] : v[2],
        v[1] < v[3] ? v[1] : v[3],
        v[0] < v[2] ? v[2] : v[0],
        v[1] < v[3] ? v[3] : v[1],
      ];
    }
    return [0, 0, 612, 792];
  }

  /// The page's content, its streams joined.
  Uint8List get content {
    final c = doc.get(dict['Contents']);
    final parts = c is List ? [for (final x in c) doc.get(x)] : [c];
    final out = BytesBuilder(copy: false);
    for (final s in parts) {
      if (s is! PdfStream) continue;
      out.add(doc.decode(s));
      out.addByte(0x0A);
    }
    return out.takeBytes();
  }
}

class _Counting implements Sink<List<int>> {
  _Counting(this.sink, this.limit);
  final ByteConversionSink sink;
  final int limit;
  int n = 0;
  @override
  void add(List<int> data) {
    n += data.length;
    if (n > limit) throw EpubProblem.tooBig;
    sink.add(data);
  }

  @override
  void close() => sink.close();
}
