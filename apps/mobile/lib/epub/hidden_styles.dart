import 'package:html/dom.dart' as dom;

/// What a book's stylesheets hide (`display: none`, `visibility: hidden`), by
/// the desktop's rules (`emphasis.py`): only rules for a tag and/or classes
/// count. What any other rule might show again stays.
class HiddenStyles {
  HiddenStyles(Iterable<String> sources) {
    var n = 0;
    for (final css in sources) {
      final text = css.length > _maxCss ? css.substring(0, _maxCss) : css;
      for (final (selectors, declarations) in _blocks(text)) {
        final change = _decides(declarations);
        if (change.isEmpty) continue;
        for (final s in selectors.split(',')) {
          final selector = s.trim();
          final simple = _simple.matchAsPrefix(selector);
          if (simple != null && simple.end == selector.length) {
            final rule = _rule(simple, n++, change);
            if (rule.tag.isNotEmpty || rule.classes.isNotEmpty) {
              _rules.add(rule);
            }
          } else if (change.containsValue(false) &&
              !_pseudoElement.hasMatch(selector)) {
            final last = _simple.matchAsPrefix(
              selector.split(_combinator).last,
            );
            if (last != null) _shown.add(_rule(last, 0, change));
          }
        }
      }
    }
    _hides = _rules.any((r) => r.change.containsValue(true));
    _rules.sort((a, b) {
      final classes = a.classes.length - b.classes.length;
      if (classes != 0) return classes;
      final tags = (a.tag.isEmpty ? 0 : 1) - (b.tag.isEmpty ? 0 : 1);
      return tags != 0 ? tags : a.n - b.n;
    });
  }

  static const _maxCss = 1000000;
  static final _comment = RegExp(r'/\*[\s\S]*?(?:\*/|$)');
  static final _combinator = RegExp(r'[\s>+~]+');
  static final _pseudoElement = RegExp(
    '::|:(?:before|after|first-l)',
    caseSensitive: false,
  );
  static final _simple = RegExp(r'([a-zA-Z][\w-]*|\*)?((?:\.[\w-]+)*)');
  static final _brace = RegExp('[{}]');

  final _rules = <_Rule>[];
  final _shown = <_Rule>[];
  late final bool _hides;

  static _Rule _rule(Match m, int n, Map<String, bool> change) => (
    tag: (m[1] ?? '').toLowerCase().replaceAll('*', ''),
    classes: m[2]!.split('.').where((c) => c.isNotEmpty).toSet(),
    n: n,
    change: change,
  );

  /// The top-level selectors with their declarations: nothing inside `@media`.
  static Iterable<(String, String)> _blocks(String source) sync* {
    final css = source.replaceAll(_comment, ' ');
    var pos = 0;
    while (true) {
      final open = css.indexOf('{', pos);
      if (open < 0) return;
      // "@import ...;" has no block of its own.
      final selectors = css.substring(pos, open).split(';').last.trim();
      var end = css.indexOf('}', open);
      if (end < 0) return;
      if (selectors.startsWith('@')) {
        var depth = 0;
        end = -1;
        for (final m in _brace.allMatches(css, open)) {
          depth += m[0] == '{' ? 1 : -1;
          if (depth == 0) {
            end = m.start;
            break;
          }
        }
        if (end < 0) return;
      } else {
        yield (selectors, css.substring(open + 1, end));
      }
      pos = end + 1;
    }
  }

  /// Whether `display` and `visibility` hide, where [declarations] say so.
  static Map<String, bool> _decides(String declarations) {
    final out = <String, bool>{};
    for (final d in declarations.split(';')) {
      final colon = d.indexOf(':');
      if (colon < 0) continue;
      final name = d.substring(0, colon).trim().toLowerCase();
      if (name != 'display' && name != 'visibility') continue;
      final value = d
          .substring(colon + 1)
          .toLowerCase()
          .replaceAll('!important', ' ')
          .trim();
      if (value.isEmpty || value == 'inherit' || value == 'unset') continue;
      out[name] = value == 'none' || value == 'hidden';
    }
    return out;
  }

  /// Gives what is hidden below [body] the `hidden` attribute.
  void mark(dom.Element body) {
    if (!_hides) return;
    for (final e in body.getElementsByTagName('*')) {
      bool matches(_Rule r) =>
          (r.tag.isEmpty || r.tag == e.localName) &&
          e.classes.containsAll(r.classes);
      final state = <String, bool>{};
      for (final r in _rules) {
        if (matches(r)) state.addAll(r.change);
      }
      if (!state.containsValue(true)) continue;
      state.addAll(_decides(e.attributes['style'] ?? ''));
      if (state.containsValue(true) && !_shown.any(matches)) {
        e.attributes['hidden'] = '';
      }
    }
  }
}

typedef _Rule = ({
  String tag,
  Set<String> classes,
  int n,
  Map<String, bool> change,
});
