import 'dart:typed_data';

import 'pdf_objects.dart';
import 'pdf_widths.dart';

/// One character code of a string shown in a font: what it reads as and how
/// far it moves the pen (in thousandths of the font size).
typedef PdfGlyph = ({String text, double width, bool space});

/// A font of a page, as far as reading its text goes: which bytes make one
/// code, what each code means, and how wide it is.
class PdfFont {
  PdfFont._(this.name, this.bold, this.italic);

  final String name;
  final bool bold, italic;

  bool _twoBytes = false;

  /// Whether its characters go down the page, each as high as the font size.
  bool vertical = false;

  /// How many bytes a code has is said by the kind of font: one, or two for
  /// Identity. A ToUnicode map can say otherwise, by mistake.
  bool _lengthKnown = false;
  List<(int, int, int)> _ranges = const []; // bytes, low, high
  final _unicode = <int, String>{};
  final _widths = <int, double>{};
  double _defaultWidth = 500;

  /// Whether text in it can be read (a font with codes nobody can map,
  /// like an embedded CJK font without a ToUnicode map, can't).
  bool readable = true;

  static PdfFont of(PdfDocument doc, Object? ref) {
    final d = doc.get(ref);
    if (d is! PdfDict) return PdfFont._('', false, false);
    final base = _nameOf(doc.get(d['BaseFont'])) ?? '';
    final clean = base.contains('+')
        ? base.substring(base.indexOf('+') + 1)
        : base;
    final lower = clean.toLowerCase();
    final descriptor = _fontDescriptor(doc, d);
    final flags = doc.get(descriptor?['Flags']);
    final weight = doc.get(descriptor?['FontWeight']);
    final bold =
        RegExp(
          r'bold|black|heavy|semibold|demi|medi(?!um)|-bd|\bbd\b',
        ).hasMatch(lower) ||
        (weight is num && weight >= 600) ||
        (flags is int && flags & (1 << 18) != 0);
    final italic =
        lower.contains('italic') ||
        lower.contains('oblique') ||
        (flags is int && flags & (1 << 6) != 0);
    final f = PdfFont._(clean, bold, italic);
    final sub = _nameOf(doc.get(d['Subtype']));
    if (sub == 'Type0') {
      f._type0(doc, d);
    } else {
      f._simple(doc, d, sub, flags is int && flags & 4 != 0, lower);
    }
    final map = doc.get(d['ToUnicode']);
    if (map is PdfStream) f._toUnicode(doc.decode(map));
    if (sub == 'Type0' && f._unicode.isEmpty && !f._identityLatin) {
      f.readable = false;
    }
    return f;
  }

  static PdfDict? _fontDescriptor(PdfDocument doc, PdfDict d) {
    final own = doc.get(d['FontDescriptor']);
    if (own is PdfDict) return own;
    final kids = doc.get(d['DescendantFonts']);
    if (kids is List && kids.isNotEmpty) {
      final k = doc.get(kids.first);
      if (k is PdfDict) {
        final fd = doc.get(k['FontDescriptor']);
        if (fd is PdfDict) return fd;
      }
    }
    return null;
  }

  /// Identity-H with no map: the codes may still be Unicode (some writers
  /// do that); tried when nothing else is known.
  bool _identityLatin = false;

  void _type0(PdfDocument doc, PdfDict d) {
    _twoBytes = true;
    _ranges = const [(2, 0, 0xFFFF)];
    final enc = doc.get(d['Encoding']);
    if (enc is PdfStream) {
      _codespace(doc.decode(enc));
      vertical = doc.get(enc.dict['WMode']) == 1;
    } else if (enc is PdfName && enc.name.startsWith('Identity')) {
      _identityLatin = false;
      _lengthKnown = true;
    }
    if (enc is PdfName && enc.name.endsWith('-V')) vertical = true;
    final kids = doc.get(d['DescendantFonts']);
    final cid = kids is List && kids.isNotEmpty ? doc.get(kids.first) : null;
    if (cid is PdfDict) {
      final dw = doc.get(cid['DW']);
      _defaultWidth = dw is num ? dw.toDouble() : 1000;
      final w = doc.get(cid['W']);
      if (w is List) {
        var i = 0;
        var n = 0;
        while (i < w.length && n < 100000) {
          final a = doc.get(w[i]);
          final b = i + 1 < w.length ? doc.get(w[i + 1]) : null;
          if (a is! int) break;
          if (b is List) {
            for (var k = 0; k < b.length; k++) {
              final v = doc.get(b[k]);
              if (v is num) _widths[a + k] = v.toDouble();
            }
            i += 2;
            n += b.length;
          } else {
            final c = i + 2 < w.length ? doc.get(w[i + 2]) : null;
            if (b is! int || c is! num) break;
            for (var k = a; k <= b && k - a < 65536; k++) {
              _widths[k] = c.toDouble();
            }
            i += 3;
            n += b - a + 1;
          }
        }
      }
    }
  }

  void _simple(
    PdfDocument doc,
    PdfDict d,
    String? sub,
    bool symbolic,
    String lower,
  ) {
    _ranges = const [(1, 0, 0xFF)];
    _lengthKnown = true;
    final first = doc.get(d['FirstChar']);
    final widths = doc.get(d['Widths']);
    if (first is int && widths is List) {
      for (var i = 0; i < widths.length && i < 256; i++) {
        final v = doc.get(widths[i]);
        if (v is num) _widths[first + i] = v.toDouble();
      }
    }
    final descriptor = _fontDescriptor(doc, d);
    final missing = doc.get(descriptor?['MissingWidth']);
    // About half an em, a little less so that a gap is never missed.
    _defaultWidth = missing is num && missing > 0 ? missing.toDouble() : 450;
    if (sub == 'Type3') {
      // Widths in glyph space: scaled by the font matrix to thousandths.
      final m = doc.get(d['FontMatrix']);
      if (m is List && m.isNotEmpty && doc.get(m.first) is num) {
        final s = (doc.get(m.first) as num).toDouble() * 1000;
        for (final k in _widths.keys.toList()) {
          _widths[k] = _widths[k]! * s;
        }
      }
    }
    // The encoding: a base and its differences.
    final enc = doc.get(d['Encoding']);
    List<String?> table;
    final named = enc is PdfName
        ? enc.name
        : enc is PdfDict
        ? _nameOf(doc.get(enc['BaseEncoding']))
        : null;
    if (named == 'WinAnsiEncoding') {
      table = winAnsi;
    } else if (named == 'MacRomanEncoding') {
      table = macRoman;
    } else if (named == 'StandardEncoding') {
      table = standard;
    } else if (lower.startsWith('symbol') || lower.contains('dingbat')) {
      table = List.filled(256, null);
    } else if (sub == 'TrueType' || !symbolic) {
      table = sub == 'TrueType' ? winAnsi : standard;
    } else {
      table = standard;
    }
    final names = [...table];
    if (enc is PdfDict) {
      final diffs = doc.get(enc['Differences']);
      if (diffs is List) {
        var code = 0;
        for (final x in diffs) {
          final v = doc.get(x);
          if (v is int) {
            code = v;
          } else if (v is PdfName) {
            if (code >= 0 && code < 256) names[code] = v.name;
            code++;
          }
        }
      }
    }
    for (var c = 0; c < 256; c++) {
      final n = names[c];
      if (n == null) continue;
      final u = glyphText(n);
      if (u != null) _unicode[c] = u;
    }
    // The 14 standard fonts may come without widths: every reader has them.
    if (_widths.isEmpty && sub != 'Type3') {
      final known = standardWidths(lower, bold: bold, italic: italic);
      if (known == null) return;
      for (final e in _unicode.entries) {
        if (known(e.value) case final w?) _widths[e.key] = w;
      }
    }
  }

  /// A ToUnicode map: `bfchar` and `bfrange`, and the code lengths.
  void _toUnicode(Uint8List data) {
    final lex = PdfLexer(data);
    final stack = <Object?>[];
    var guard = 0;
    final mapped = <int, String>{};
    while (!lex.atEnd && guard++ < 2000000) {
      final t = lex.next(refs: false);
      if (t is! PdfKeyword) {
        stack.add(t);
        continue;
      }
      switch (t.word) {
        case 'begincodespacerange' when !_lengthKnown:
          _ranges = [];
          _readCodespace(lex);
        case 'beginbfchar':
          while (!lex.atEnd) {
            final a = lex.next(refs: false);
            if (a is PdfKeyword) break;
            final b = lex.next(refs: false);
            if (a is PdfString && b is PdfString) {
              mapped[_int(a.bytes)] = _utf16(b.bytes);
            } else if (a is PdfString && b is PdfName) {
              final u = glyphText(b.name);
              if (u != null) mapped[_int(a.bytes)] = u;
            }
          }
        case 'beginbfrange':
          while (!lex.atEnd) {
            final a = lex.next(refs: false);
            if (a is PdfKeyword) break;
            final b = lex.next(refs: false);
            final c = lex.next(refs: false);
            if (a is! PdfString || b is! PdfString) continue;
            final lo = _int(a.bytes), hi = _int(b.bytes);
            if (hi < lo || hi - lo > 65535) continue;
            if (c is PdfString) {
              final units = _units(c.bytes);
              if (units.isEmpty) continue;
              for (var k = 0; k <= hi - lo; k++) {
                final u = [...units];
                u[u.length - 1] += k;
                mapped[lo + k] = String.fromCharCodes(u);
              }
            } else if (c is List) {
              for (var k = 0; k < c.length && k <= hi - lo; k++) {
                final v = c[k];
                if (v is PdfString) mapped[lo + k] = _utf16(v.bytes);
              }
            }
          }
      }
      stack.clear();
    }
    if (_ranges.isEmpty) {
      _ranges = [(_twoBytes ? 2 : 1, 0, _twoBytes ? 0xFFFF : 0xFF)];
    }
    _unicode.addAll(mapped);
  }

  void _codespace(Uint8List data) {
    final lex = PdfLexer(data);
    var guard = 0;
    while (!lex.atEnd && guard++ < 100000) {
      final t = lex.next(refs: false);
      if (t is PdfKeyword && t.word == 'begincodespacerange') {
        _ranges = [];
        _readCodespace(lex);
      }
    }
    if (_ranges.isEmpty) _ranges = const [(2, 0, 0xFFFF)];
  }

  void _readCodespace(PdfLexer lex) {
    final r = <(int, int, int)>[..._ranges];
    while (!lex.atEnd) {
      final a = lex.next(refs: false);
      if (a is PdfKeyword) break;
      final b = lex.next(refs: false);
      if (a is PdfString && b is PdfString && a.bytes.isNotEmpty) {
        r.add((a.bytes.length, _int(a.bytes), _int(b.bytes)));
      }
    }
    _ranges = r;
  }

  static int _int(Uint8List b) {
    var v = 0;
    for (final x in b.length > 4 ? b.sublist(0, 4) : b) {
      v = v << 8 | x;
    }
    return v;
  }

  static List<int> _units(Uint8List b) => [
    for (var i = 0; i + 1 < b.length; i += 2) b[i] << 8 | b[i + 1],
  ];

  static String _utf16(Uint8List b) => b.length == 1
      ? String.fromCharCode(b[0])
      : String.fromCharCodes(_units(b));

  /// The codes in [bytes] with their text and width.
  List<PdfGlyph> glyphs(Uint8List bytes) {
    final out = <PdfGlyph>[];
    var i = 0;
    while (i < bytes.length) {
      var n = 1;
      var code = bytes[i];
      if (_ranges.length != 1 || _ranges.first.$1 != 1) {
        n = 0;
        // The shortest code length whose range takes these bytes.
        for (var len = 1; len <= 4 && i + len <= bytes.length; len++) {
          var v = 0;
          for (var k = 0; k < len; k++) {
            v = v << 8 | bytes[i + k];
          }
          if (_ranges.any((r) => r.$1 == len && v >= r.$2 && v <= r.$3)) {
            n = len;
            code = v;
            break;
          }
        }
        if (n == 0) {
          n = _twoBytes && i + 1 < bytes.length ? 2 : 1;
          code = n == 2 ? bytes[i] << 8 | bytes[i + 1] : bytes[i];
        }
      }
      i += n;
      final text =
          _unicode[code] ??
          (_identityLatin || !_twoBytes
              ? (code >= 0x20 && code < 0x7F ? String.fromCharCode(code) : '')
              : '');
      out.add((
        text: text,
        width: _widths[code] ?? _defaultWidth,
        space: n == 1 && code == 0x20,
      ));
    }
    return out;
  }
}

String? _nameOf(Object? v) => v is PdfName ? v.name : null;

/// What a glyph name reads as: from the Adobe glyph list (the names in use),
/// `uniXXXX` and `uXXXX[XX]`, else null.
String? glyphText(String name) {
  final base = name.contains('.') ? name.substring(0, name.indexOf('.')) : name;
  final known = _glyphs[base];
  if (known != null) return known;
  if (base.length == 1) return base;
  final uni = RegExp(r'^uni([0-9A-Fa-f]{4})+$').firstMatch(base);
  if (uni != null) {
    final hex = base.substring(3);
    return String.fromCharCodes([
      for (var i = 0; i + 4 <= hex.length; i += 4)
        int.parse(hex.substring(i, i + 4), radix: 16),
    ]);
  }
  final u = RegExp(r'^u([0-9A-Fa-f]{4,6})$').firstMatch(base);
  if (u != null) {
    final v = int.parse(u.group(1)!, radix: 16);
    if (v <= 0x10FFFF) return String.fromCharCode(v);
  }
  // Ligatures written as f_i.
  if (base.contains('_')) {
    final parts = [for (final p in base.split('_')) glyphText(p)];
    if (parts.every((p) => p != null)) return parts.join();
  }
  return null;
}

/// WinAnsiEncoding's glyph names, from 0x20; its upper half is cp1252.
const _winAnsiNames = [
  'space', 'exclam', 'quotedbl', 'numbersign', 'dollar', 'percent', //
  'ampersand', 'quotesingle', 'parenleft', 'parenright', 'asterisk', 'plus',
  'comma', 'hyphen', 'period', 'slash', 'zero', 'one', 'two', 'three', 'four',
  'five', 'six', 'seven', 'eight', 'nine', 'colon', 'semicolon', 'less',
  'equal', 'greater', 'question', 'at', 'A', 'B', 'C', 'D', 'E', 'F', 'G',
  'H', 'I', 'J', 'K', 'L', 'M', 'N', 'O', 'P', 'Q', 'R', 'S', 'T', 'U', 'V',
  'W', 'X', 'Y', 'Z', 'bracketleft', 'backslash', 'bracketright',
  'asciicircum', 'underscore', 'grave', 'a', 'b', 'c', 'd', 'e', 'f', 'g',
  'h', 'i', 'j', 'k', 'l', 'm', 'n', 'o', 'p', 'q', 'r', 's', 't', 'u', 'v',
  'w', 'x', 'y', 'z', 'braceleft', 'bar', 'braceright', 'asciitilde', null,
  'Euro', null, 'quotesinglbase', 'florin', 'quotedblbase', 'ellipsis',
  'dagger', 'daggerdbl', 'circumflex', 'perthousand', 'Scaron',
  'guilsinglleft', 'OE', null, 'Zcaron', null, null, 'quoteleft',
  'quoteright', 'quotedblleft', 'quotedblright', 'bullet', 'endash', 'emdash',
  'tilde', 'trademark', 'scaron', 'guilsinglright', 'oe', null, 'zcaron',
  'Ydieresis', 'space', 'exclamdown', 'cent', 'sterling', 'currency', 'yen',
  'brokenbar', 'section', 'dieresis', 'copyright', 'ordfeminine',
  'guillemotleft', 'logicalnot', 'hyphen', 'registered', 'macron', 'degree',
  'plusminus', 'twosuperior', 'threesuperior', 'acute', 'mu', 'paragraph',
  'periodcentered', 'cedilla', 'onesuperior', 'ordmasculine',
  'guillemotright', 'onequarter', 'onehalf', 'threequarters', 'questiondown',
  'Agrave', 'Aacute', 'Acircumflex', 'Atilde', 'Adieresis', 'Aring', 'AE',
  'Ccedilla', 'Egrave', 'Eacute', 'Ecircumflex', 'Edieresis', 'Igrave',
  'Iacute', 'Icircumflex', 'Idieresis', 'Eth', 'Ntilde', 'Ograve', 'Oacute',
  'Ocircumflex', 'Otilde', 'Odieresis', 'multiply', 'Oslash', 'Ugrave',
  'Uacute', 'Ucircumflex', 'Udieresis', 'Yacute', 'Thorn', 'germandbls',
  'agrave', 'aacute', 'acircumflex', 'atilde', 'adieresis', 'aring', 'ae',
  'ccedilla', 'egrave', 'eacute', 'ecircumflex', 'edieresis', 'igrave',
  'iacute', 'icircumflex', 'idieresis', 'eth', 'ntilde', 'ograve', 'oacute',
  'ocircumflex', 'otilde', 'odieresis', 'divide', 'oslash', 'ugrave',
  'uacute', 'ucircumflex', 'udieresis', 'yacute', 'thorn', 'ydieresis',
];

/// cp1252's 0x80 to 0x9F.
const _cp1252 = [
  0x20AC, 0, 0x201A, 0x0192, 0x201E, 0x2026, 0x2020, 0x2021, 0x02C6, //
  0x2030, 0x0160, 0x2039, 0x0152, 0, 0x017D, 0, 0, 0x2018, 0x2019, 0x201C,
  0x201D, 0x2022, 0x2013, 0x2014, 0x02DC, 0x2122, 0x0161, 0x203A, 0x0153, 0,
  0x017E, 0x0178,
];

final List<String?> winAnsi = [
  ...List<String?>.filled(0x20, null),
  ..._winAnsiNames,
];

/// StandardEncoding: ASCII but for its quotes, and an upper half of its own.
final List<String?> standard = () {
  final t = [...winAnsi];
  t[0x27] = 'quoteright';
  t[0x60] = 'quoteleft';
  for (var c = 0x7F; c < 0x100; c++) {
    t[c] = null;
  }
  const upper = {
    0xA1: 'exclamdown', 0xA2: 'cent', 0xA3: 'sterling', 0xA4: 'fraction', //
    0xA5: 'yen', 0xA6: 'florin', 0xA7: 'section', 0xA8: 'currency',
    0xA9: 'quotesingle', 0xAA: 'quotedblleft', 0xAB: 'guillemotleft',
    0xAC: 'guilsinglleft', 0xAD: 'guilsinglright', 0xAE: 'fi', 0xAF: 'fl',
    0xB1: 'endash', 0xB2: 'dagger', 0xB3: 'daggerdbl', 0xB4: 'periodcentered',
    0xB6: 'paragraph', 0xB7: 'bullet', 0xB8: 'quotesinglbase',
    0xB9: 'quotedblbase', 0xBA: 'quotedblright', 0xBB: 'guillemotright',
    0xBC: 'ellipsis', 0xBD: 'perthousand', 0xBF: 'questiondown', 0xC1: 'grave',
    0xC2: 'acute', 0xC3: 'circumflex', 0xC4: 'tilde', 0xC5: 'macron',
    0xC6: 'breve', 0xC7: 'dotaccent', 0xC8: 'dieresis', 0xCA: 'ring',
    0xCB: 'cedilla', 0xCD: 'hungarumlaut', 0xCE: 'ogonek', 0xCF: 'caron',
    0xD0: 'emdash', 0xE1: 'AE', 0xE3: 'ordfeminine', 0xE8: 'Lslash',
    0xE9: 'Oslash', 0xEA: 'OE', 0xEB: 'ordmasculine', 0xF1: 'ae',
    0xF5: 'dotlessi', 0xF8: 'lslash', 0xF9: 'oslash', 0xFA: 'oe',
    0xFB: 'germandbls',
  };
  upper.forEach((k, v) => t[k] = v);
  return t;
}();

/// MacRomanEncoding: ASCII, and the letters of its upper half that books
/// use.
final List<String?> macRoman = () {
  final t = [...winAnsi];
  for (var c = 0x7F; c < 0x100; c++) {
    t[c] = null;
  }
  const upper = [
    'Adieresis', 'Aring', 'Ccedilla', 'Eacute', 'Ntilde', 'Odieresis', //
    'Udieresis', 'aacute', 'agrave', 'acircumflex', 'adieresis', 'atilde',
    'aring', 'ccedilla', 'eacute', 'egrave', 'ecircumflex', 'edieresis',
    'iacute', 'igrave', 'icircumflex', 'idieresis', 'ntilde', 'oacute',
    'ograve', 'ocircumflex', 'odieresis', 'otilde', 'uacute', 'ugrave',
    'ucircumflex', 'udieresis', 'dagger', 'degree', 'cent', 'sterling',
    'section', 'bullet', 'paragraph', 'germandbls', 'registered', 'copyright',
    'trademark', 'acute', 'dieresis', null, 'AE', 'Oslash', null, 'plusminus',
    null, null, 'yen', 'mu', null, null, null, null, null, 'ordfeminine',
    'ordmasculine', null, 'ae', 'oslash', 'questiondown', 'exclamdown',
    'logicalnot', null, 'florin', null, null, 'guillemotleft',
    'guillemotright', 'ellipsis', 'space', 'Agrave', 'Atilde', 'Otilde', 'OE',
    'oe', 'endash', 'emdash', 'quotedblleft', 'quotedblright', 'quoteleft',
    'quoteright', 'divide', null, 'ydieresis', 'Ydieresis', 'fraction',
    'currency', 'guilsinglleft', 'guilsinglright', 'fi', 'fl',
  ];
  for (var i = 0; i < upper.length; i++) {
    t[0x80 + i] = upper[i];
  }
  return t;
}();

final Map<String, String> _glyphs = () {
  final m = <String, String>{};
  for (var i = 0; i < _winAnsiNames.length; i++) {
    final n = _winAnsiNames[i];
    if (n == null) continue;
    final code = 0x20 + i;
    final u = code >= 0x80 && code < 0xA0 ? _cp1252[code - 0x80] : code;
    if (u != 0) m.putIfAbsent(n, () => String.fromCharCode(u));
  }
  m['space'] = ' ';
  m['hyphen'] = '-';
  const extra = {
    'quoteright': 0x2019, 'quoteleft': 0x2018, 'fi': 0xFB01, 'fl': 0xFB02, //
    'ff': 0xFB00, 'ffi': 0xFB03, 'ffl': 0xFB04, 'dotlessi': 0x0131,
    'Lslash': 0x0141, 'lslash': 0x0142, 'minus': 0x2212, 'fraction': 0x2044,
    'nbspace': 0xA0, 'sfthyphen': 0xAD, 'breve': 0x02D8, 'dotaccent': 0x02D9,
    'ring': 0x02DA, 'ogonek': 0x02DB, 'caron': 0x02C7, 'hungarumlaut': 0x02DD,
    'periodcentered': 0xB7, 'endash': 0x2013, 'emdash': 0x2014,
    'quotedblleft': 0x201C, 'quotedblright': 0x201D, 'bullet': 0x2022,
    'ellipsis': 0x2026, 'dagger': 0x2020, 'daggerdbl': 0x2021,
    'perthousand': 0x2030, 'trademark': 0x2122, 'Euro': 0x20AC,
    'guilsinglleft': 0x2039, 'guilsinglright': 0x203A,
    'quotesinglbase': 0x201A, 'quotedblbase': 0x201E, 'florin': 0x0192,
    'circumflex': 0x02C6, 'tilde': 0x02DC, 'OE': 0x0152, 'oe': 0x0153,
    'Scaron': 0x0160, 'scaron': 0x0161, 'Zcaron': 0x017D, 'zcaron': 0x017E,
    'Ydieresis': 0x0178, 'arrowright': 0x2192, 'arrowleft': 0x2190,
    'bulletoperator': 0x2219, 'middot': 0xB7, 'figuredash': 0x2012,
    'hyphentwo': 0x2010, 'quotereversed': 0x201B,
  };
  extra.forEach((k, v) => m[k] = String.fromCharCode(v));
  return m;
}();
