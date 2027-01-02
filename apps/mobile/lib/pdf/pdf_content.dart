import 'dart:math' as math;
import 'dart:typed_data';

import 'package:unorm_dart/unorm_dart.dart' as unorm;

import 'pdf_fonts.dart';
import 'pdf_objects.dart';
import 'visual_order.dart';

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
  PdfPageContent(
    this.runs,
    this.pictured,
    this.width,
    this.height,
    this._place, {
    this.columns = false,
  });

  /// A page that couldn't be read: nothing on it.
  PdfPageContent.empty()
    : runs = const [],
      pictured = 0,
      width = 612,
      height = 792,
      columns = false,
      _place = _identity;
  final List<PdfRun> runs;
  final double pictured;
  final double width, height;

  /// Whether its lines are the columns of a page that is turned on its side.
  final bool columns;
  final _M _place;

  /// How high a point of the file's page is in here; null when that depends
  /// on an [x] that isn't given.
  double? heightOf(double? x, double y) => x == null && _place[1] != 0
      ? null
      : _place[1] * (x ?? 0) + _place[3] * y + _place[5];
}

/// A character of Chinese or Japanese, in a column too.
final cjk = RegExp(
  r'[\u3000-\u30ff\u31f0-\u31ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff'
  r'\uff00-\uffef\ufe10-\ufe19\ufe30-\ufe48]|[\u{20000}-\u{3ffff}]',
  unicode: true,
);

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
  final turn = page.rotation;
  final shown = _read(doc, page, turn);
  // Japanese in columns: with the page on its side they are lines, the
  // rightmost one at the top.
  if (shown.columns) {
    return _read(doc, page, (turn + 270) % 360, columns: true).content;
  }
  if (turn == 0 || shown.turned <= shown.upright) return shown.content;
  // Shown on its side: read it all the same.
  final drawn = _read(doc, page, 0);
  return (drawn.upright > shown.upright ? drawn : shown).content;
}

/// [page] turned clockwise by [turn] degrees, with how many characters stand
/// upright then, how many don't, and whether its text runs down in columns.
/// [columns]: it does, and is turned so that they are lines.
({PdfPageContent content, int upright, int turned, bool columns}) _read(
  PdfDocument doc,
  PdfPage page,
  int turn, {
  bool columns = false,
}) {
  final [x0, y0, x1, y1] = page.box;
  final place = switch (turn) {
    90 => <double>[0, -1, 1, 0, -y0, x1],
    180 => <double>[-1, 0, 0, -1, x1, y1],
    270 => <double>[0, 1, -1, 0, y1, -x0],
    _ => <double>[1, 0, 0, 1, -x0, -y0],
  };
  final r = _Interpreter(doc, columns);
  r.run(page.content, page.resources, place, 0);
  final w = x1 - x0, h = y1 - y0, area = w * h;
  final side = turn % 180 != 0;
  return (
    content: PdfPageContent(
      r.runs,
      area <= 0 ? 0 : (r.pictured / area).clamp(0, 1).toDouble(),
      side ? h : w,
      side ? w : h,
      place,
      columns: columns,
    ),
    upright: r.upright,
    turned: r.turned,
    columns: r.down >= 3 && r.down >= 2 * r.across,
  );
}

class _Interpreter {
  _Interpreter(this.doc, this.columns);
  final PdfDocument doc;
  final bool columns;
  final runs = <PdfRun>[];
  double pictured = 0;
  int upright = 0, turned = 0;

  /// How many Chinese and Japanese characters stand right below the one before
  /// them, and how many beside it.
  int down = 0, across = 0;
  (double, double)? _last;
  int _tokens = 0;
  static const _maxTokens = 4000000;
  final _fonts = <Object, PdfFont>{};

  void run(Uint8List data, PdfDict? resources, _M ctm, int depth) {
    if (depth > 8) return;
    var gs = _State()..ctm = ctm;
    final stack = <_State>[];
    _M tm = _identity, tlm = _identity;
    final spans = <(String, int)?>[]; // marked content: its text, first run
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
        if (font.readable) text.write(_drawn(g.text));
        final more = gs.charSpace + (g.space ? gs.wordSpace : 0);
        tm = font.vertical
            ? _mul([1, 0, 0, 1, 0, more - gs.size], tm)
            : _mul([
                1,
                0,
                0,
                1,
                (g.width / 1000 * gs.size + more) * gs.scale,
                0,
              ], tm);
      }
      final end = _mul([
        gs.size * gs.scale,
        0,
        0,
        gs.size,
        0,
        gs.rise,
      ], _mul(tm, gs.ctm));
      var s = text.toString();
      // A letter drawn in parts, with what it reads as beside it.
      if (s.trim().isEmpty && spans.lastOrNull != null) s = '\u0000';
      if (s.trim().isEmpty) return;
      final a = start[0], b = start[1], c = start[2], d = start[3];
      _follow(s, start, end, math.sqrt(c * c + d * d));
      // Characters that stand upright in a column lie on their back here: each
      // takes the place on the line that it takes in the column.
      if (columns && b > 0 && a.abs() <= b * 0.05 && c < 0) {
        final size = -c;
        if (size < 1) return;
        if (font.vertical) {
          final y = start[5] - size * .35;
          runs.add(PdfRun(s, start[4], end[4], y, size, font.bold));
          return;
        }
        final top = start[4] - size * .88;
        final y = (start[5] + end[5]) / 2 - size * .35;
        // "12" across the column, one digit after the other.
        if (runs.lastOrNull case final p?
            when (p.x0 - top).abs() < size * .1 &&
                y > p.y &&
                y - p.y < size * 1.2) {
          runs.last = PdfRun(p.text + s, top, p.x1, y, size, p.bold);
          return;
        }
        runs.add(PdfRun(s, top, top + size, y, size, font.bold));
        return;
      }
      // Upright text only: a stamp up the margin is not part of the book.
      if (a <= 0 || b.abs() > a * 0.05 || d <= 0 || c.abs() > d * 0.05) {
        turned += s.length;
        return;
      }
      upright += s.length;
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
                final back = -i / 1000 * gs.size;
                tm = gs.font?.vertical ?? false
                    ? _mul([1, 0, 0, 1, 0, back], tm)
                    : _mul([1, 0, 0, 1, back * gs.scale, 0], tm);
              }
            }
          }
        case 'BMC':
          spans.add(spans.lastOrNull);
        case 'BDC':
          final actual = ops.lastOrNull is PdfDict
              ? doc.get((ops.last as PdfDict)['ActualText'])
              : null;
          spans.add(
            actual is PdfString && actual.text.trim().isNotEmpty
                ? (actual.text, runs.length)
                : spans.lastOrNull,
          );
        case 'EMC':
          if (spans.isEmpty) break;
          final span = spans.removeLast();
          if (span != null && span != spans.lastOrNull) _actual(span);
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

  void _follow(String s, _M start, _M end, double size) {
    final n = cjk.allMatches(s).length;
    if (n == 0) {
      if (s != '\u0000') _last = null;
      return;
    }
    void step(double dx, double dy, int n) {
      // Lines of one character each are further apart.
      if (-dy > 2 * dx.abs() && -dy < size * 1.4 * n) down += n;
      if (dx.abs() > 2 * dy.abs()) across += n;
    }

    if (_last case (final x, final y)) step(start[4] - x, start[5] - y, 1);
    if (n > 1) step(end[4] - start[4], end[5] - start[5], n - 1);
    _last = (start[4], start[5]);
  }

  /// The runs of a [span] of which the file says how it reads, as that text:
  /// where its glyphs say nothing, and for Arabic, whose letters can be drawn
  /// as a shape and its dots.
  void _actual((String, int) span) {
    final (text, from) = span;
    if (runs.length <= from) return;
    final parts = runs.sublist(from);
    final blank = parts.every((r) => r.text.replaceAll('\u0000', '').isEmpty);
    final main = parts.reduce((a, b) => b.x1 - b.x0 > a.x1 - a.x0 ? b : a);
    if (!blank &&
        (!hasRightToLeft(text) ||
            parts.any((r) => (r.y - main.y).abs() > main.size))) {
      parts.removeWhere((r) => r.text == '\u0000');
      runs
        ..length = from
        ..addAll(parts);
      return;
    }
    runs
      ..length = from
      ..add(
        PdfRun(
          _drawn(text),
          parts.map((r) => r.x0).reduce(math.min),
          parts.map((r) => r.x1).reduce(math.max),
          main.y,
          main.size,
          main.bold,
        ),
      );
  }

  static final _joinedForm = RegExp('[\ufb1d-\ufdff\ufe70-\ufefc]');

  /// A glyph of Hebrew or Arabic as its letters, from left to right like the
  /// glyphs around it.
  static String _drawn(String glyph) {
    if (!hasRightToLeft(glyph)) return glyph;
    final letters = glyph.replaceAllMapped(
      _joinedForm,
      (m) => unorm.nfkc(m[0]!),
    );
    return drawingOrder(letters);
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
