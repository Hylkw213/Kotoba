import 'dart:math' as math;
import 'dart:typed_data';

import 'pdf_fonts.dart';
import 'pdf_objects.dart';

/// A piece of text placed on a page: one string of a `Tj` or `TJ`, in page
/// space (points, y up).
class PdfRun {
  PdfRun(this.text, this.x0, this.x1, this.y, this.size, this.bold);
  final String text;
  final double x0, x1, y, size;
  final bool bold;
}

/// What is on a page: its text in the order it is drawn, and how much of
/// it pictures cover (0 to 1; a scan is all picture).
class PdfPageContent {
  PdfPageContent(this.runs, this.pictured, this.width, this.height);

  /// A page that couldn't be read: nothing on it.
  PdfPageContent.empty()
    : runs = const [],
      pictured = 0,
      width = 612,
      height = 792;
  final List<PdfRun> runs;
  final double pictured;
  final double width, height;
}

typedef _M = List<double>; // a b c d e f

_M _mul(_M m, _M n) => [
  m[0] * n[0] + m[1] * n[2],
  m[0] * n[1] + m[1] * n[3],
  m[2] * n[0] + m[3] * n[2],
  m[2] * n[1] + m[3] * n[3],
  m[4] * n[0] + m[5] * n[2] + n[4],
  m[4] * n[1] + m[5] * n[3] + n[5],
];

const _M _identity = [1, 0, 0, 1, 0, 0];

class _State {
  _State();
  _M ctm = _identity;
  PdfFont? font;
  double size = 0, charSpace = 0, wordSpace = 0, scale = 1, leading = 0;
  double rise = 0;

  _State copy() => _State()
    ..ctm = ctm
    ..font = font
    ..size = size
    ..charSpace = charSpace
    ..wordSpace = wordSpace
    ..scale = scale
    ..leading = leading
    ..rise = rise;
}

/// Reads the text of [page]: every string drawn, where, in which size.
/// Bounded: forms nest at most 8 deep, and a page has at most a few million
/// tokens.
PdfPageContent readPage(PdfDocument doc, PdfPage page) {
  final r = _Interpreter(doc);
  final box = page.box;
  final shift = <double>[1, 0, 0, 1, -box[0], -box[1]];
  r.run(page.content, page.resources, shift, 0);
  final w = box[2] - box[0], h = box[3] - box[1];
  final area = w * h;
  return PdfPageContent(
    r.runs,
    area <= 0 ? 0 : (r.pictured / area).clamp(0, 1).toDouble(),
    w,
    h,
  );
}

class _Interpreter {
  _Interpreter(this.doc);
  final PdfDocument doc;
  final runs = <PdfRun>[];
  double pictured = 0;
  int _tokens = 0;
  static const _maxTokens = 4000000;
  final _fonts = <Object, PdfFont>{};

  void run(Uint8List data, PdfDict? resources, _M ctm, int depth) {
    if (depth > 8) return;
    var gs = _State()..ctm = ctm;
    final stack = <_State>[];
    _M tm = _identity, tlm = _identity;
    final ops = <Object?>[];
    final lex = PdfLexer(data);

    num n(int i) {
      final v = i >= 0 && i < ops.length ? ops[i] : null;
      return v is num ? v : 0;
    }

    void show(Uint8List bytes) {
      final font = gs.font;
      if (font == null) return;
      final glyphs = font.glyphs(bytes);
      final text = StringBuffer();
      _M start = _mul([
        gs.size * gs.scale,
        0,
        0,
        gs.size,
        0,
        gs.rise,
      ], _mul(tm, gs.ctm));
      for (final g in glyphs) {
        if (font.readable) text.write(g.text);
        final tx =
            (g.width / 1000 * gs.size +
                gs.charSpace +
                (g.space ? gs.wordSpace : 0)) *
            gs.scale;
        tm = _mul([1, 0, 0, 1, tx, 0], tm);
      }
      final end = _mul([
        gs.size * gs.scale,
        0,
        0,
        gs.size,
        0,
        gs.rise,
      ], _mul(tm, gs.ctm));
      final s = text.toString();
      if (s.trim().isEmpty) return;
      // Upright text only: a stamp up the margin is not part of the book.
      final a = start[0], b = start[1], c = start[2], d = start[3];
      if (a <= 0 || b.abs() > a * 0.05 || d <= 0 || c.abs() > d * 0.05) {
        return;
      }
      final size = math.sqrt(c * c + d * d);
      if (size < 1) return; // hidden text
      runs.add(PdfRun(s, start[4], end[4], start[5], size, font.bold));
    }

    PdfFont font(Object? name) {
      final fonts = doc.get(resources?['Font']);
      final ref = fonts is PdfDict && name is PdfName ? fonts[name.name] : null;
      if (ref == null) return PdfFont.of(doc, null);
      final key = ref is PdfRef ? ref : Object();
      return _fonts.putIfAbsent(key, () => PdfFont.of(doc, ref));
    }

    void newLine(double tx, double ty) {
      tlm = _mul([1, 0, 0, 1, tx, ty], tlm);
      tm = tlm;
    }

    while (true) {
      if (++_tokens > _maxTokens) return;
      final t = lex.next(refs: false);
      if (t == null && lex.pos >= data.length) return;
      if (t is! PdfKeyword) {
        ops.add(t);
        if (ops.length > 10000) ops.clear();
        continue;
      }
      switch (t.word) {
        case 'q':
          if (stack.length < 64) stack.add(gs.copy());
        case 'Q':
          if (stack.isNotEmpty) gs = stack.removeLast();
        case 'cm':
          if (ops.length >= 6) {
            gs.ctm = _mul([
              for (var i = 0; i < 6; i++) n(ops.length - 6 + i).toDouble(),
            ], gs.ctm);
          }
        case 'BT':
          tm = _identity;
          tlm = _identity;
        case 'Tf':
          if (ops.length >= 2) {
            gs.font = font(ops[ops.length - 2]);
            gs.size = n(ops.length - 1).toDouble();
          }
        case 'Tc':
          gs.charSpace = n(ops.length - 1).toDouble();
        case 'Tw':
          gs.wordSpace = n(ops.length - 1).toDouble();
        case 'Tz':
          gs.scale = n(ops.length - 1) / 100;
        case 'TL':
          gs.leading = n(ops.length - 1).toDouble();
        case 'Ts':
          gs.rise = n(ops.length - 1).toDouble();
        case 'Td':
          newLine(n(ops.length - 2).toDouble(), n(ops.length - 1).toDouble());
        case 'TD':
          gs.leading = -n(ops.length - 1).toDouble();
          newLine(n(ops.length - 2).toDouble(), n(ops.length - 1).toDouble());
        case 'Tm':
          if (ops.length >= 6) {
            tlm = [
              for (var i = 0; i < 6; i++) n(ops.length - 6 + i).toDouble(),
            ];
            tm = tlm;
          }
        case 'T*':
          newLine(0, -gs.leading);
        case 'Tj':
          if (ops.lastOrNull case final PdfString s) show(s.bytes);
        case "'":
          newLine(0, -gs.leading);
          if (ops.lastOrNull case final PdfString s) show(s.bytes);
        case '"':
          if (ops.length >= 3) {
            gs.wordSpace = n(ops.length - 3).toDouble();
            gs.charSpace = n(ops.length - 2).toDouble();
          }
          newLine(0, -gs.leading);
          if (ops.lastOrNull case final PdfString s) show(s.bytes);
        case 'TJ':
          if (ops.lastOrNull case final List<Object?> items) {
            for (final i in items) {
              if (i is PdfString) {
                show(i.bytes);
              } else if (i is num) {
                tm = _mul([1, 0, 0, 1, -i / 1000 * gs.size * gs.scale, 0], tm);
              }
            }
          }
        case 'Do':
          final name = ops.lastOrNull;
          final xs = doc.get(resources?['XObject']);
          final x = xs is PdfDict && name is PdfName
              ? doc.get(xs[name.name])
              : null;
          if (x is PdfStream) {
            final sub = doc.get(x.dict['Subtype']);
            if (sub is PdfName && sub.name == 'Image') {
              _picture(gs.ctm);
            } else if (sub is PdfName && sub.name == 'Form') {
              final m = doc.get(x.dict['Matrix']);
              final matrix = m is List && m.length == 6
                  ? [for (final v in m) (doc.get(v) as num? ?? 0).toDouble()]
                  : _identity;
              final res = doc.get(x.dict['Resources']);
              run(
                doc.decode(x),
                res is PdfDict ? res : resources,
                _mul(matrix, gs.ctm),
                depth + 1,
              );
            }
          }
        case 'BI':
          _skipInlineImage(lex, data);
          _picture(gs.ctm);
      }
      ops.clear();
    }
  }

  void _picture(_M ctm) {
    pictured += (ctm[0] * ctm[3] - ctm[1] * ctm[2]).abs();
  }

  /// From `BI` past `EI`: the picture's bytes are not tokens.
  static void _skipInlineImage(PdfLexer lex, Uint8List data) {
    while (true) {
      final t = lex.next(refs: false);
      if (t == null && lex.pos >= data.length) return;
      if (t is PdfKeyword && t.word == 'ID') break;
    }
    var i = lex.pos + 1;
    while (i + 2 < data.length) {
      if (data[i] == 0x45 &&
          data[i + 1] == 0x49 &&
          _white(data[i - 1]) &&
          (i + 2 >= data.length || _white(data[i + 2]))) {
        lex.pos = i + 2;
        return;
      }
      i++;
    }
    lex.pos = data.length;
  }

  static bool _white(int c) =>
      c == 0x20 || c == 0x0A || c == 0x0D || c == 0x09 || c == 0x0C || c == 0;
}
