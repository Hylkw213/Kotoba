import 'dart:async';
import 'dart:convert';
import 'dart:io';
import 'dart:isolate';
import 'dart:math' as math;

import 'package:path/path.dart' as p;

import '../epub/epub_import.dart' show ImportedBook;
import '../epub/epub_text.dart';
import '../epub/zip_file.dart' show EpubProblem;
import 'pdf_content.dart';
import 'pdf_objects.dart';
import 'visual_order.dart';

/// Reads the PDF [pdf] into the folder [into] like `importEpub` does an
/// EPUB (`chunks.json`, `text.json`), off the main thread.
///
/// Basic, next to the desktop: the text as it is drawn, without the
/// headers, footers and page numbers that repeat on every page, its lines
/// and hyphenated words joined again, headings by their size, chapters from
/// the outline. No OCR: a scan throws [EpubProblem.scanned].
Future<ImportedBook> importPdf(
  String pdf,
  String into, {
  void Function(double)? onProgress,
  Duration patience = const Duration(minutes: 3),
}) async {
  final port = ReceivePort();
  Isolate? worker;
  try {
    worker = await Isolate.spawn(_work, (
      pdf,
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
        default:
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
  final (pdf, into, port) = job;
  Object answer;
  try {
    answer = importPdfHere(pdf, into, onProgress: port.send);
  } on EpubProblem catch (e) {
    answer = e;
  } on FileSystemException catch (e) {
    answer = e;
  }
  port.send(answer);
}

/// [importPdf] on this thread.
ImportedBook importPdfHere(
  String pdf,
  String into, {
  void Function(double)? onProgress,
}) {
  final file = File(pdf);
  if (file.lengthSync() > PdfDocument.maxFile) throw EpubProblem.tooBig;
  try {
    final doc = PdfDocument.open(file.readAsBytesSync());
    final r = readPdf(doc, onProgress: onProgress);
    File(p.join(into, 'chunks.json')).writeAsStringSync(
      jsonEncode([for (final c in r.text.chunks) c.toJson()]),
    );
    File(
      p.join(into, 'text.json'),
    ).writeAsStringSync(jsonEncode(r.text.book.toJson()));
    return ImportedBook(
      title: r.title,
      authors: r.authors,
      language: r.language,
      words: r.text.words,
      sentences: r.text.book.sentences.length,
      lastRead: r.text.lastRead,
      hasCover: false,
    );
  } on EpubProblem {
    rethrow;
  } on FileSystemException {
    rethrow;
  } catch (_) {
    throw EpubProblem.damaged;
  }
}

/// A PDF's text, and what it says about itself.
class PdfBook {
  PdfBook(this.text, this.title, this.authors, this.language, this.blocks);
  final EpubText text;

  /// Its paragraphs and headings, in order.
  final List<TextBlock> blocks;
  final String title;
  final List<String> authors;
  final String? language;
}

/// A line of text on a page.
class _Line {
  _Line(this.page, this.text, this.x0, this.x1, this.y, this.size, this.bold);
  final int page;
  String text;
  final double x0, x1, y, size;
  final bool bold;
  double indent = 0, right = 0;
}

/// A paragraph or heading, and where it starts.
class _Para {
  _Para(this.first);
  final _Line first;
  final buf = StringBuffer();
  int heading = 0;
  bool boldOnly = true;

  /// A footnote, or the words in a figure: shown, not read (as the
  /// desktop does with notes and figures).
  bool note = false;
  int lines = 1;
  double size = 0;
  _Line? last;
}

PdfBook readPdf(PdfDocument doc, {void Function(double)? onProgress}) {
  final pages = doc.pages;
  if (pages.isEmpty) throw EpubProblem.noText;
  final contents = <PdfPageContent>[];
  final drawn = <_Line>[];
  for (var i = 0; i < pages.length; i++) {
    // A damaged page is left out, not the whole book.
    PdfPageContent c;
    try {
      c = readPage(doc, pages[i]);
    } on EpubProblem {
      rethrow;
    } catch (_) {
      c = PdfPageContent.empty();
    }
    contents.add(c);
    drawn.addAll(_lines(i, c.runs));
    onProgress?.call((i + 1) / pages.length * .9);
  }
  final rightToLeft = mostlyRightToLeft([for (final l in drawn) l.text]);
  final lines = [
    for (final l in drawn) _inReadingOrder(l, contents[l.page], rightToLeft),
  ];

  // A scan: pages of pictures with (next to) no text on them.
  final words = <int>[for (var i = 0; i < pages.length; i++) 0];
  for (final l in lines) {
    words[l.page] += _space.allMatches(l.text).length + 1;
  }
  final scans = [
    for (var i = 0; i < pages.length; i++)
      if (contents[i].pictured > .5 && words[i] < 10) i,
  ];
  final total = words.fold(0, (a, b) => a + b);
  if (scans.length * 2 >= pages.length && total < 50 * pages.length) {
    throw EpubProblem.scanned;
  }
  if (total == 0) throw EpubProblem.noText;

  final body = _bodySize(lines);
  final kept = _withoutMargins(lines, contents, body)
    // A mark on a line of its own ("¹" before an affiliation).
    // So are the kana beside a Japanese word that say how it is read.
    ..removeWhere(
      (l) =>
          l.size < body * .85 && _mark.hasMatch(l.text) ||
          l.size < body * .65 && _onlyKana.hasMatch(l.text),
    );
  _edges(kept);
  final paras = _paragraphs(kept, body, [for (final c in contents) c.height]);
  _headingLevels(paras, body);

  final blocks = <TextBlock>[];
  final starts = <_Line>[];
  for (final para in paras) {
    var text = para.buf.toString().replaceAll(_space, ' ').trim();
    if (para.heading == 0) text = _withoutCitations(text);
    if (text.isEmpty) continue;
    blocks.add(TextBlock(text, para.heading, para.note, const []));
    starts.add(para.first);
  }
  if (blocks.isEmpty) throw EpubProblem.noText;

  final info = doc.info;
  String? infoText(String key) {
    final v = doc.get(info?[key]);
    final t = v is PdfString ? v.text.replaceAll(_space, ' ').trim() : '';
    return t.isEmpty ? null : t;
  }

  final title = _title(infoText('Title'), blocks);
  final author = infoText('Author');
  final lang = doc.get(doc.root?['Lang']);
  final language = lang is PdfString && lang.text.trim().isNotEmpty
      ? lang.text.trim()
      : rightToLeft
      ? languageByScript([for (final b in blocks) b.text])
      : null;
  final chapters = _chapters(doc, blocks, starts, title, contents);
  final text = buildBookText(blocks, chapters, language: language);
  onProgress?.call(1);
  return PdfBook(
    text,
    title,
    author == null
        ? const []
        : [
            for (final a in author.split(RegExp(r'\s*(?:;|\band\b|&)\s*')))
              if (a.trim().isNotEmpty) a.trim(),
          ],
    language,
    blocks,
  );
}

final _space = RegExp(r'\s+');

final _citation = RegExp(
  r'\[\s*\d+(?:\s*[-–,]\s*\d+)*\s*\](?:\s*[-–,]\s*\[\s*\d+(?:\s*[-–,]\s*\d+)*\s*\])*',
);
final _authorYear = RegExp(
  r"\([A-Z][\w'-]*(?:\s+et al\.?|\s+(?:and|&)\s+[A-Z][\w'-]*|(?:,\s*[A-Z][\w'-]*)*)?"
  r',?\s*\d{4}[a-z]?\)',
);
final _url = RegExp(r'''https?://\S+?(?=[.,;:!?)"']*(?:\s|$))''');

/// Without what a listener does not want read out, as the desktop takes it
/// out: citations ("[3]–[5]", "(Smith, 2020)") and web links.
String _withoutCitations(String text) => text
    .replaceAll(_citation, '')
    .replaceAll(_authorYear, '')
    .replaceAll(_url, '')
    .replaceAllMapped(RegExp(r' +([.,;:)])'), (m) => m[1]!)
    .replaceAll(RegExp(r'\( *\)'), '')
    .replaceAll(RegExp(r'  +'), ' ')
    .trim();

/// Chinese characters that Chrome and others write as the radical that looks
/// the same: U+2F00 to U+2FD5 in order, and ones of U+2E80 to U+2EF3.
final _kangxi =
    '一丨丶丿乙亅二亠人儿入八冂冖冫几凵刀力勹匕匚匸十卜卩厂厶又口囗土士夂夊夕大女子宀寸小尢尸屮山巛工己巾干幺广廴'
            '廾弋弓彐彡彳心戈戶手支攴文斗斤方无日曰月木欠止歹殳毋比毛氏气水火爪父爻爿片牙牛犬玄玉瓜瓦甘生用田疋疒癶白皮皿'
            '目矛矢石示禸禾穴立竹米糸缶网羊羽老而耒耳聿肉臣自至臼舌舛舟艮色艸虍虫血行衣襾見角言谷豆豕豸貝赤走足身車辛辰辵'
            '邑酉釆里金長門阜隶隹雨靑非面革韋韭音頁風飛食首香馬骨高髟鬥鬯鬲鬼魚鳥鹵鹿麥麻黃黍黑黹黽鼎鼓鼠鼻齊齒龍龜龠'
        .runes
        .toList();
const _radicals = {
  0x2E81: '厂',
  0x2E83: '乚',
  0x2E85: '亻',
  0x2E89: '刂',
  0x2E8B: '㔾',
  0x2E8C: '小',
  0x2E8D: '小',
  0x2E8E: '兀',
  0x2E8F: '尣',
  0x2E93: '幺',
  0x2E96: '忄',
  0x2E97: '心',
  0x2E99: '攵',
  0x2E9F: '母',
  0x2EA0: '民',
  0x2EA1: '氵',
  0x2EA2: '氺',
  0x2EA3: '灬',
  0x2EA8: '犭',
  0x2EAD: '礻',
  0x2EB1: '罓',
  0x2EB2: '罒',
  0x2EB9: '耂',
  0x2EBC: '月',
  0x2EBE: '艹',
  0x2EBF: '艹',
  0x2EC0: '艹',
  0x2EC1: '虎',
  0x2EC2: '衤',
  0x2EC4: '西',
  0x2EC5: '见',
  0x2EC6: '角',
  0x2EC9: '贝',
  0x2ECB: '车',
  0x2ECC: '辶',
  0x2ECD: '辶',
  0x2ECE: '辶',
  0x2ECF: '阝',
  0x2ED0: '钅',
  0x2ED1: '長',
  0x2ED2: '镸',
  0x2ED3: '长',
  0x2ED4: '门',
  0x2ED6: '阝',
  0x2ED7: '雨',
  0x2ED8: '青',
  0x2ED9: '韦',
  0x2EDA: '页',
  0x2EDB: '风',
  0x2EDC: '飞',
  0x2EDD: '食',
  0x2EDF: '飠',
  0x2EE0: '饣',
  0x2EE2: '马',
  0x2EE3: '骨',
  0x2EE4: '鬼',
  0x2EE5: '鱼',
  0x2EE6: '鸟',
  0x2EE7: '卤',
  0x2EE8: '麦',
  0x2EE9: '黄',
  0x2EEA: '黾',
  0x2EEB: '斉',
  0x2EEC: '齐',
  0x2EED: '歯',
  0x2EEE: '齿',
  0x2EEF: '竜',
  0x2EF0: '龙',
  0x2EF2: '亀',
  0x2EF3: '龟',
};

/// Punctuation drawn for a column of text, U+FE10 to U+FE19 and U+FE30 to
/// U+FE48, as it is written elsewhere.
final _upright = '，、。：；！？〖〗…'.runes.toList();
final _uprightBrackets = '‥—–＿＿（）｛｝〔〕【】《》〈〉「」『』﹅﹆［］'.runes.toList();

/// Ligatures, look-alikes and spaces as a voice reads them.
String _clean(String s) {
  final out = StringBuffer();
  for (final r in s.runes) {
    switch (r) {
      case 0xFB00:
        out.write('ff');
      case 0xFB01:
        out.write('fi');
      case 0xFB02:
        out.write('fl');
      case 0xFB03:
        out.write('ffi');
      case 0xFB04:
        out.write('ffl');
      case 0xFB05 || 0xFB06:
        out.write('st');
      case 0xA0 || 0x2002 || 0x2003 || 0x2009 || 0x202F:
        out.write(' ');
      case 0xFFFD || 0xFEFF || 0x200B:
        break;
      case >= 0xFE10 && <= 0xFE19:
        out.writeCharCode(_upright[r - 0xFE10]);
      case >= 0xFE30 && <= 0xFE48:
        out.writeCharCode(_uprightBrackets[r - 0xFE30]);
      case >= 0x2F00 && <= 0x2FD5:
        out.writeCharCode(_kangxi[r - 0x2F00]);
      case >= 0x2E80 && <= 0x2EF3:
        out.write(_radicals[r] ?? String.fromCharCode(r));
      default:
        if (r < 0x20 && r != 0x09) {
          out.write(' ');
        } else {
          out.writeCharCode(r);
        }
    }
  }
  return out.toString();
}

/// [l] as it is read. In a book that runs from right to left it is measured
/// from the right edge of its [page]: where it starts.
_Line _inReadingOrder(_Line l, PdfPageContent page, bool rightToLeft) {
  final text = readingOrder(l.text, rightToLeft: rightToLeft);
  if (!rightToLeft) return l..text = text;
  final w = page.width;
  return _Line(l.page, text, w - l.x1, w - l.x0, l.y, l.size, l.bold);
}

/// The runs of a page as lines: runs drawn one after the other on the same
/// baseline, left to right, or in any order where the text runs from right to
/// left. A small raised run (a footnote mark) stays on its line.
List<_Line> _lines(int page, List<PdfRun> runs) {
  final out = <_Line>[];
  List<PdfRun>? cur;
  var y = 0.0, size = 0.0, x0 = 0.0, x1 = 0.0;
  var rtl = false, apart = 0.0;
  void flush() {
    var rs = cur;
    if (rs == null || rs.isEmpty) return;
    if (rtl) {
      final order = rs.indexed.toList()
        ..sort((a, b) {
          final x = a.$2.x0.compareTo(b.$2.x0);
          return x != 0 ? x : a.$1.compareTo(b.$1);
        });
      rs = [for (final (_, r) in order) r];
    }
    final buf = StringBuffer();
    var bold = 0, all = 0;
    PdfRun? prev;
    apart = _letterSpacing(rs, apart);
    var main = rs.first;
    for (final r in rs) {
      final t = _clean(r.text);
      if (prev != null) {
        final gap = r.x0 - prev.x1;
        final s = math.max(r.size, prev.size);
        final text = buf.toString();
        if (gap > s * .12 + apart &&
            !text.endsWith(' ') &&
            !t.startsWith(' ') &&
            !_unspaced(text, t)) {
          buf.write(' ');
        }
      }
      buf.write(t);
      final letters = t.trim().length;
      all += letters;
      if (r.bold) bold += letters;
      if (r.text.length > main.text.length) main = r;
      prev = r;
    }
    var text = buf.toString().replaceAll(_space, ' ').trim();
    // The radical stands for the Chinese 戶 as well as the Japanese 戸.
    if (text.contains('戶') && _kana.hasMatch(text)) {
      text = text.replaceAll('戶', '戸');
    }
    if (text.isNotEmpty) {
      out.add(
        _Line(
          page,
          text,
          rs.first.x0,
          rs.map((r) => r.x1).reduce(math.max),
          main.y,
          main.size,
          all > 0 && bold >= all * .7,
        ),
      );
    }
    cur = null;
  }

  for (final r in runs) {
    final c = cur;
    if (c != null) {
      final s = math.max(size, r.size);
      final dy = (r.y - y).abs();
      final raised = r.size < size * .85 && dy < size * .6;
      // The words of some Arabic typefaces slope down to the left.
      final slope = isArabic(r.text) && isArabic(c.last.text);
      final sameLine =
          dy < s * .3 || raised || (slope && (r.y - c.last.y).abs() < s * .8);
      final back = (rtl || hasRightToLeft(r.text)) && r.x1 < x0 + s * .5;
      final onward = back
          ? x0 - r.x1 < s * 1.5
          : r.x0 > x1 - s * .5 && r.x0 - x1 < s * 6;
      // A note or affiliation mark ("Smith¹,²"): not read out.
      if (sameLine && onward && raised && r.y > y && _mark.hasMatch(r.text)) {
        x1 = math.max(x1, r.x1);
        continue;
      }
      if (sameLine && onward) {
        c.add(r);
        rtl = rtl || hasRightToLeft(r.text);
        x0 = math.min(x0, r.x0);
        x1 = math.max(x1, r.x1);
        if (!raised && r.size > size) {
          size = r.size;
          y = r.y;
        }
        continue;
      }
      flush();
    }
    cur = [r];
    y = r.y;
    size = r.size;
    x0 = r.x0;
    x1 = r.x1;
    rtl = hasRightToLeft(r.text);
  }
  flush();
  return out;
}

final _oneLetter = RegExp(r'^\p{L}$', unicode: true);
final _letter = RegExp(r'\p{L}', unicode: true);

/// The space between the letters of a line that is set with them apart, most
/// drawn on their own; 0 for any other line. Words are apart by more: by .2 of
/// the size it can't be told from a row of single letters. A few letters go
/// by the line [before].
double _letterSpacing(List<PdfRun> line, double before) {
  final gaps = [
    for (var i = 1; i < line.length; i++)
      if (_oneLetter.hasMatch(line[i - 1].text) &&
          _oneLetter.hasMatch(line[i].text))
        line[i].x0 - line[i - 1].x1,
  ]..sort();
  // Kerning also draws a letter on its own here and there, as in "A Tower".
  final letters = line.fold(0, (n, r) => n + _letter.allMatches(r.text).length);
  if (gaps.length * 2 < letters - 1) return 0;
  final size = line.first.size;
  if (gaps.length < 4) {
    return gaps.every((g) => (g - before).abs() < size * .03) ? before : 0;
  }
  final usual = gaps[gaps.length ~/ 2];
  return usual > size * .08 && usual < size * .2 ? usual : 0;
}

final _kana = RegExp(r'[\u3041-\u30ff]');
final _onlyKana = RegExp(r'^[\u3041-\u30ff\s]+$');

/// Whether [a] and [b] follow each other in Chinese or Japanese, which have
/// no spaces: the end of a line is not the end of a word there.
bool _unspaced(String a, String b) =>
    a.isNotEmpty &&
    b.isNotEmpty &&
    cjk.hasMatch(String.fromCharCode(a.runes.last)) &&
    cjk.hasMatch(String.fromCharCode(b.runes.first));

final _mark = RegExp(r'^[\d,*†‡§¶\s]+$');

double _round(double v) => (v * 2).round() / 2;

/// The size most of the text is in.
double _bodySize(List<_Line> lines) {
  final count = <double, int>{};
  for (final l in lines) {
    count[_round(l.size)] = (count[_round(l.size)] ?? 0) + l.text.length;
  }
  return count.entries.reduce((a, b) => a.value >= b.value ? a : b).key;
}

final _pageNumber = RegExp(
  r'^(?:page\s+|p\.\s*)?[-–—(\[]?\s*(?:\d{1,4}|[ivxlcdm]{1,7})\s*[-–—)\]]?'
  r'(?:\s*(?:of|/|van)\s*\d{1,4})?$',
  caseSensitive: false,
);

final _capitalNumber = RegExp(r'^[IVXLCDM]+$');
final _bareNumber = RegExp(r'^\d{1,4}$');
final _digits = RegExp(r'\d+');

/// "Chapter 3", "CHAPTER IV. The Door", "Section 2", "Day 1", "第3章".
final _chapterName = RegExp(
  r'^(?:(?:chapter|part|book|volume|act|letter|canto|scene|section|lesson|'
  r'day|week|unit|teil|buch|band|kapitel|deel|boek|hoofdstuk|partie|livre|'
  r'chapitre|parte|libro|livro|cap[ií]tulo|capitolo|rozdzia[lł]|kapitola)'
  r'\s+(?:\d{1,3}|[ivxlc]+)(?![\p{L}\d])|第[\d〇一二三四五六七八九十百]+[章話话回部巻卷編编篇])',
  caseSensitive: false,
  unicode: true,
);

/// "Chapter 3   41", "41  Chapter 3".
final _numberAndPage = RegExp(r'\d.*\s\d+$|^\d+\s.*\d');

/// Without what repeats at the top and bottom of the pages (running heads,
/// footers) and the page numbers there. "Chapter 1" and "Chapter 2" in big
/// type stay: they differ only in their number too, but each is there once in
/// that size. So does a big "1", unless it goes up with the pages.
List<_Line> _withoutMargins(
  List<_Line> lines,
  List<PdfPageContent> pages,
  double body,
) {
  bool margin(_Line l) {
    final h = pages[l.page].height, w = pages[l.page].width;
    return l.y > h * .88 ||
        l.y < h * .12 ||
        // The top and bottom of a page that is turned on its side.
        (pages[l.page].columns && (l.x1 < w * .12 || l.x0 > w * .88));
  }

  String key(_Line l) =>
      '${_round(l.size)}|${l.text.toLowerCase().replaceAll(_digits, '#').replaceAll(_space, ' ')}';
  final onPages = <String, Set<int>>{};
  String inSize(_Line l) => '${_round(l.size)}|${l.text}';
  final times = <String, int>{};
  // The size of each page's number.
  final numbers = <int, double>{};
  for (final l in lines) {
    if (!margin(l)) continue;
    (onPages[key(l)] ??= {}).add(l.page);
    times[inSize(l)] = (times[inSize(l)] ?? 0) + 1;
    if (_pageNumber.hasMatch(l.text)) {
      numbers[l.page] = math.min(numbers[l.page] ?? l.size, l.size);
    }
  }
  // The pages where a line's number is the same distance from the page's: that
  // is the page's number. Not where the page has one in smaller type: short
  // chapters go up with the pages as well.
  final steps = <String, Set<int>>{};
  Iterable<String> stepsOf(_Line l) => [
    for (final m in _digits.allMatches(l.text))
      if (m[0]!.length <= 4) '${key(l)}|${int.parse(m[0]!) - l.page}',
  ];
  bool numberElsewhere(_Line l) =>
      (numbers[l.page] ?? double.infinity) < l.size - .5;
  for (final l in lines) {
    if (!margin(l) || numberElsewhere(l)) continue;
    for (final s in stepsOf(l)) {
      (steps[s] ??= {}).add(l.page);
    }
  }
  final enough = math.min(3, math.max(2, pages.length));
  bool countsPages(_Line l) =>
      !numberElsewhere(l) &&
      stepsOf(l).any((s) => (steps[s]?.length ?? 0) >= enough);
  bool chapter(_Line l) {
    if (l.y <= pages[l.page].height * .88 || times[inSize(l)] != 1) {
      return false;
    }
    final t = l.text;
    final counts = countsPages(l);
    if (counts && _numberAndPage.hasMatch(t)) return false;
    final big = l.size >= body * 1.5;
    if (_pageNumber.hasMatch(t)) {
      return big &&
          (_capitalNumber.hasMatch(t) || (_bareNumber.hasMatch(t) && !counts));
    }
    return big ||
        (l.size >= body * 1.15 &&
            (_chapterName.hasMatch(t) || (_digits.hasMatch(t) && !counts)));
  }

  final need = math.max(3, (pages.length * .4).ceil());
  return [
    for (final l in lines)
      if (!margin(l) ||
          chapter(l) ||
          !(_pageNumber.hasMatch(l.text) ||
              (pages.length >= 3 && onPages[key(l)]!.length >= need)))
        l,
  ];
}

/// Each line's indent from the left edge of its column, and where that
/// column ends.
void _edges(List<_Line> lines) {
  final byPage = <int, List<_Line>>{};
  for (final l in lines) {
    (byPage[l.page] ??= []).add(l);
  }
  for (final ls in byPage.values) {
    // Left edges: where three lines or more start.
    final starts = <int, int>{};
    for (final l in ls) {
      starts[l.x0.round()] = (starts[l.x0.round()] ?? 0) + 1;
    }
    final edges = [
      for (final MapEntry(key: x, value: n) in starts.entries)
        if (n >= 3) x.toDouble(),
    ]..sort();
    final rights = <double, List<double>>{};
    for (final l in ls) {
      final edge = edges.lastWhere(
        (e) => e <= l.x0 + 1.5 && l.x0 - e < l.size * 4,
        orElse: () => l.x0,
      );
      // A column doesn't start this close to another: that is an indent, also
      // when three paragraphs on the page have it.
      var column = edge;
      for (final e in edges.reversed) {
        if (e < column && column - e < l.size * 4) column = e;
      }
      l.indent = l.x0 - column;
      (rights[edge] ??= []).add(l.x1);
      l.right = edge; // for now: its column
    }
    final ends = {
      for (final MapEntry(key: e, value: xs) in rights.entries)
        e: (xs..sort())[(xs.length * .9).floor().clamp(0, xs.length - 1)],
    };
    for (final l in ls) {
      l.right = ends[l.right] ?? l.x1;
    }
  }
}

final _ends = RegExp(r'''[.!?…:;"”’»)\]。！？：；」』）]$''');

/// A numbered heading on a line of its own: "II. METHOD", "3.2 Results".
final _numbered = RegExp(
  r'^(?:[IVXLC]{1,6}\.|\d{1,2}(?:\.\d{1,2})*\.?|[A-H]\.)\s+\p{Lu}[^.!?:;,]{0,80}$',
  unicode: true,
);
final _noteMark = RegExp(r'^(?:\d{1,3}|[*†‡§¶]+)\s');
final _sentenceEnd = RegExp(r'''[.!?…"”’»)。！？」』）]$''');

/// Whether the first word of [l] would have fit at the end of [p]: then
/// [p] ended its paragraph (works for ragged lines too). Widths are
/// guessed for fonts that come without them: on the wide side.
bool _roomFor(_Line p, _Line l) {
  // Chinese and Japanese go on with any character, each as wide as it is high.
  if (_unspaced(p.text, l.text)) return p.x1 + 2.5 * l.size < p.right;
  final word = l.text.split(' ').first;
  return p.x1 + (word.length + 1) * l.size * .55 + l.size < p.right;
}

final _lowerStart = RegExp(r'^[\p{Ll}]', unicode: true);
final _hyphenEnd = RegExp(r'[\p{L}][-\u00AD\u2010]$', unicode: true);

final _word = RegExp(r"[\p{L}]+(?:['’-][\p{L}]+)*", unicode: true);
final _wrappedEnd = RegExp(r"([\p{L}]+(?:['’-][\p{L}]+)*)-$", unicode: true);

/// How often each word is written in [lines], lowercased, hyphens kept;
/// not the words cut at a line's end (as the desktop counts them).
Map<String, int> _wordCounts(List<_Line> lines) {
  final out = <String, int>{};
  var afterWrap = false;
  for (final l in lines) {
    final t = l.text.toLowerCase();
    final m = _wrappedEnd.firstMatch(t);
    final end = m?.start ?? t.length;
    final words = [
      for (final w in _word.allMatches(t.substring(0, end))) w[0]!,
    ];
    for (final w in afterWrap ? words.skip(1) : words) {
      out[w] = (out[w] ?? 0) + 1;
    }
    afterWrap = m != null;
  }
  return out;
}

/// Written with a hyphen whatever the line does.
const _hyphenPrefixes = {
  'self', 'well', 'non', 'half', 'cross', 'semi', 'quasi', 'mid', //
};

/// Whether the hyphen at the end of [before] belongs to the word
/// ("self-aware") rather than to the line break ("pre-dicts"): how the book
/// writes the word elsewhere, else its prefix.
bool _keepsHyphen(String before, String after, Map<String, int> counts) {
  final a = _wrappedEnd.firstMatch(before.toLowerCase())?.group(1);
  final b = _word.firstMatch(after.toLowerCase())?[0];
  if (a == null || b == null) return false;
  final joined = counts['$a$b'] ?? 0, hyphenated = counts['$a-$b'] ?? 0;
  if (joined != hyphenated) return hyphenated > joined;
  return _hyphenPrefixes.contains(a.split(RegExp(r"['’-]")).last);
}

/// The lines as paragraphs and headings.
List<_Para> _paragraphs(List<_Line> lines, double body, List<double> heights) {
  final out = <_Para>[];
  bool heading(_Line l) => l.size >= body * 1.12;
  final gaps = <double>[];
  for (var i = 1; i < lines.length; i++) {
    final a = lines[i - 1], b = lines[i];
    if (a.page == b.page &&
        (a.size - body).abs() < .5 &&
        (b.size - body).abs() < .5) {
      final dy = a.y - b.y;
      if (dy > 0 && dy < body * 3) gaps.add(dy);
    }
  }
  // The usual distance between lines: the most common one (the smaller
  // of equals).
  final seen = <double, int>{};
  for (final g in gaps) {
    seen[_round(g)] = (seen[_round(g)] ?? 0) + 1;
  }
  final spacing = seen.isEmpty
      ? body * 1.2
      : seen.entries
            .reduce(
              (a, b) =>
                  b.value > a.value || (b.value == a.value && b.key < a.key)
                  ? b
                  : a,
            )
            .key;

  final counts = _wordCounts(lines);
  _Para? cur;
  for (final l in lines) {
    final p = cur?.last;
    var start = p == null;
    if (p != null) {
      final big = heading(l), wasBig = heading(p);
      final dy = p.y - l.y;
      final sameFlow = l.page == p.page && dy > -l.size;
      if (big != wasBig || (big && (l.size - p.size).abs() > .5)) {
        start = true;
      } else if (big) {
        start = !sameFlow || dy > spacing * 2.5;
      } else if ((l.size - p.size).abs() > body * .15) {
        start = true;
      } else if (l.bold != p.bold && (l.bold ? cur!.boldOnly : true)) {
        start = true;
      } else if (cur!.lines == 1 && _numbered.hasMatch(p.text)) {
        start = true; // "II. METHOD" over its section
      } else if (sameFlow) {
        start =
            dy > spacing * 1.45 ||
            (l.indent > l.size * .6 &&
                (p.indent <= l.size * .6 ||
                    (_roomFor(p, l) && !_lowerStart.hasMatch(l.text)))) ||
            (_sentenceEnd.hasMatch(p.text) && _roomFor(p, l));
      } else {
        // Over a page or column: one paragraph while the sentence goes on.
        start =
            (_sentenceEnd.hasMatch(p.text) && !_lowerStart.hasMatch(l.text)) ||
            (_ends.hasMatch(p.text) && l.indent > l.size * .6);
      }
    }
    if (start) {
      cur = _Para(l)..size = l.size;
      if (heading(l)) cur.heading = 1;
      cur.note =
          l.y < heights[l.page] * .25 &&
          l.size < body * .92 &&
          _noteMark.hasMatch(l.text);
      out.add(cur);
    } else {
      final text = cur!.buf.toString();
      if (_hyphenEnd.hasMatch(text) && _lowerStart.hasMatch(l.text)) {
        // A word over two lines: one word again, its hyphen kept only
        // when it is part of it.
        final keep = text.endsWith('-') && _keepsHyphen(text, l.text, counts);
        cur.buf
          ..clear()
          ..write(keep ? text : text.substring(0, text.length - 1))
          ..write(l.text);
      } else {
        if (!_unspaced(text, l.text)) cur.buf.write(' ');
        cur.buf.write(l.text);
      }
      cur.last = l;
      cur.lines++;
      cur.boldOnly = cur.boldOnly && l.bold;
      continue;
    }
    cur.buf.write(l.text);
    cur.last = l;
    cur.boldOnly = l.bold;
  }
  return out;
}

/// Heading levels by size, the biggest first; a short bold paragraph of
/// its own, in the body size, is a heading below those.
void _headingLevels(List<_Para> paras, double body) {
  final sizes = {
    for (final p in paras)
      if (p.heading > 0) _round(p.size),
  }.toList()..sort((a, b) => b.compareTo(a));
  for (final p in paras) {
    if (p.heading > 0) {
      p.heading = math.min(sizes.indexOf(_round(p.size)) + 1, 3);
      continue;
    }
    final text = p.buf.toString();
    if ((p.boldOnly &&
            text.length < 120 &&
            !RegExp(r'[.,;]$').hasMatch(text)) ||
        (p.lines == 1 && _numbered.hasMatch(text))) {
      p.heading = math.min(sizes.length + 1, 3);
    } else if (p.size < body * .9 && text.length < p.lines * 30) {
      p.note = true; // short bits of small text: a figure's labels
    }
  }
}

final _fileName = RegExp(
  r'\.(?:pdf|docx?|odt|tex|dvi|rtf|txt|indd)$',
  caseSensitive: false,
);

/// The title the file gives, unless it is a file name or a placeholder;
/// else the first heading.
String _title(String? info, List<TextBlock> blocks) {
  var t = info?.replaceFirst(RegExp(r'^Microsoft (?:Word|PowerPoint) - '), '');
  if (t != null &&
      (_fileName.hasMatch(t) ||
          RegExp(
            r'^(?:untitled|title|document\d*)$',
            caseSensitive: false,
          ).hasMatch(t))) {
    t = null;
  }
  if (t != null) return t;
  for (final b in blocks.take(30)) {
    if (b.heading > 0 && b.text.length <= 200) return b.text;
  }
  return '';
}

/// Title, level and first block of each chapter: from the outline, else
/// from the headings, else one.
List<(String, int, int)> _chapters(
  PdfDocument doc,
  List<TextBlock> blocks,
  List<_Line> starts,
  String title,
  List<PdfPageContent> pages,
) {
  var out = <(String, int, int)>[];
  final pageOf = <PdfRef, int>{
    for (var i = 0; i < doc.pages.length; i++)
      if (doc.pages[i].ref case final PdfRef r) r: i,
  };
  for (final (name, level, page, to) in _outline(doc, pageOf)) {
    int? at;
    final top = to == null || page < 0 || page >= pages.length
        ? null
        : pages[page].heightOf(to.$1, to.$2);
    for (var i = 0; i < blocks.length; i++) {
      final s = starts[i];
      if (s.page < page) continue;
      if (s.page == page && top != null && s.y > top + s.size) continue;
      at = i;
      break;
    }
    if (at == null) continue;
    if (out.isNotEmpty && at < out.last.$3) continue;
    // Two entries for one place: the deeper one names it.
    if (out.isNotEmpty && out.last.$3 == at) out.removeLast();
    out.add((name, level, at));
  }
  if (out.isEmpty) {
    bool number(int i) =>
        _bareNumber.hasMatch(blocks[i].text) ||
        _capitalNumber.hasMatch(blocks[i].text);
    // A big "1" over "The Door" is one chapter, "1. The Door".
    bool titled(int i) =>
        number(i) &&
        i + 1 < blocks.length &&
        blocks[i + 1].heading > 0 &&
        !number(i + 1) &&
        !_chapterName.hasMatch(blocks[i + 1].text);
    for (final level in [1, 2, 3]) {
      bool listed(int i) => blocks[i].heading > 0 && blocks[i].heading <= level;
      out = [
        for (var i = 0; i < blocks.length; i++)
          if (listed(i) && !(i > 0 && listed(i - 1) && titled(i - 1)))
            (
              titled(i)
                  ? '${blocks[i].text}. ${blocks[i + 1].text}'
                  : blocks[i].text,
              blocks[i].heading,
              i,
            ),
      ];
      if (out.length > 1) break;
    }
  }
  if (out.isEmpty || out.first.$3 > 0) {
    out.insert(0, (title.isEmpty ? 'Beginning' : title, 1, 0));
  }
  return out;
}

/// The outline's entries in order: title, level, page and the point there.
List<(String, int, int, (double?, double)?)> _outline(
  PdfDocument doc,
  Map<PdfRef, int> pageOf,
) {
  final out = <(String, int, int, (double?, double)?)>[];
  final seen = <Object>{};
  final outlines = doc.get(doc.root?['Outlines']);
  if (outlines is! PdfDict) return out;

  Object? named(Object? name) {
    final key = name is PdfName
        ? name.name
        : name is PdfString
        ? latin1.decode(name.bytes, allowInvalid: true)
        : null;
    if (key == null) return null;
    final old = doc.get(doc.root?['Dests']);
    if (old is PdfDict && old[key] != null) return doc.get(old[key]);
    final names = doc.get(doc.root?['Names']);
    final tree = names is PdfDict ? doc.get(names['Dests']) : null;
    return _lookup(doc, tree, key, 0);
  }

  void walk(Object? first, int level) {
    var node = first;
    var guard = 0;
    while (node != null && guard++ < 10000 && out.length < 5000) {
      if (node is PdfRef && !seen.add(node)) return;
      final d = doc.get(node);
      if (d is! PdfDict) return;
      final t = doc.get(d['Title']);
      Object? dest = doc.get(d['Dest']);
      final action = doc.get(d['A']);
      if (dest == null && action is PdfDict) dest = doc.get(action['D']);
      if (dest is PdfName || dest is PdfString) dest = named(dest);
      if (dest is PdfDict) dest = doc.get(dest['D']);
      if (t is PdfString && dest is List && dest.isNotEmpty) {
        final pg = dest.first;
        final page = pg is PdfRef ? pageOf[pg] : (pg is int ? pg : null);
        (double?, double)? to;
        if (dest.length >= 4 && dest[1] is PdfName) {
          final kind = (dest[1] as PdfName).name;
          final v = kind == 'XYZ'
              ? doc.get(dest[3])
              : kind == 'FitH' || kind == 'FitBH'
              ? doc.get(dest[2])
              : null;
          final x = kind == 'XYZ' ? doc.get(dest[2]) : null;
          if (v is num) to = (x is num ? x.toDouble() : null, v.toDouble());
        }
        final name = t.text.replaceAll(_space, ' ').trim();
        if (page != null && name.isNotEmpty) {
          out.add((name, math.min(level, 6), page, to));
        }
      }
      if (level < 6) walk(d['First'], level + 1);
      node = d['Next'];
    }
  }

  walk(outlines['First'], 1);
  return out;
}

Object? _lookup(PdfDocument doc, Object? node, String key, int depth) {
  final d = doc.get(node);
  if (d is! PdfDict || depth > 32) return null;
  final names = doc.get(d['Names']);
  if (names is List) {
    for (var i = 0; i + 1 < names.length; i += 2) {
      final k = doc.get(names[i]);
      if (k is PdfString && latin1.decode(k.bytes, allowInvalid: true) == key) {
        return doc.get(names[i + 1]);
      }
    }
  }
  final kids = doc.get(d['Kids']);
  if (kids is List) {
    for (final k in kids) {
      final v = _lookup(doc, k, key, depth + 1);
      if (v != null) return v;
    }
  }
  return null;
}
