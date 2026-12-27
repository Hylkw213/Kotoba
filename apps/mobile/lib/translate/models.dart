// The translation models the phone can run by itself: what they are, what
// they cost in storage and memory, and which files they need. Pure Dart.
import 'dart:convert';

import '../protocol/learning.dart' show primaryLanguage;

/// One file of a model, from the maker's own server.
class ModelFile {
  const ModelFile(this.name, this.bytes, this.sha256, this.url);
  final String name, sha256, url;
  final int bytes;
}

/// What is downloaded and deleted as one: the whole model, or for Firefox
/// one direction between a language and English.
class ModelPack {
  const ModelPack(this.id, this.files, {this.from, this.to});

  /// Also its folder's name.
  final String id;
  final List<ModelFile> files;
  final String? from, to;
  int get bytes => files.fold(0, (n, f) => n + f.bytes);
}

enum TranslationModel {
  firefox(
    label: 'Firefox',
    summary:
        'Small and quick. Enough to follow a story, but clumsy, and it '
        'misses parts of Japanese sentences.',
    memoryBytes: 450 * 1024 * 1024,
    license: 'Mozilla (MPL-2.0)',
  ),
  hymt(
    label: 'Hy-MT3 1.8B',
    summary:
        'Clearly better sentences, also from Japanese. Large, slower, and '
        'it needs a phone with a lot of memory.',
    memoryBytes: 2200 * 1000 * 1000,
    license: 'Tencent (Apache-2.0)',
  );

  const TranslationModel({
    required this.label,
    required this.summary,
    required this.memoryBytes,
    required this.license,
  });
  final String label, summary, license;

  /// Measured while translating.
  final int memoryBytes;
}

/// Why a phone can or can't run a model.
enum MemoryFit { fine, tight, tooLittle }

/// [phoneBytes] is all the memory the phone has. Android keeps about half of
/// it for itself and other apps.
MemoryFit memoryFit(TranslationModel m, int? phoneBytes) {
  if (phoneBytes == null) return MemoryFit.fine;
  if (phoneBytes < m.memoryBytes * 1.5) return MemoryFit.tooLittle;
  return phoneBytes < m.memoryBytes * 2.4 ? MemoryFit.tight : MemoryFit.fine;
}

/// Which files go with which languages.
class TranslationCatalog {
  TranslationCatalog(this._firefox);
  final Map<String, ModelPack> _firefox;

  static const _cdn =
      'https://firefox-settings-attachments.cdn.mozilla.net/main-workspace/translations-models/';

  /// Reads assets/firefox_models.json (scripts/gen-firefox-models.py).
  factory TranslationCatalog.fromJson(String text) {
    final j = jsonDecode(text) as Map<String, dynamic>;
    return TranslationCatalog({
      for (final e in j.entries)
        e.key: ModelPack(
          'firefox-${e.key.replaceAll('>', '-')}',
          [
            for (final f in (e.value as Map).values.cast<List>())
              ModelFile(
                f[0] as String,
                f[1] as int,
                f[2] as String,
                '$_cdn${f[3]}',
              ),
          ],
          from: e.key.split('>').first,
          to: e.key.split('>').last,
        ),
    });
  }

  static const hymt = ModelPack('hy-mt3-1.8b-q4', [
    ModelFile(
      'Hy-MT3-1.8B-Q4_K_M.gguf',
      1348432160,
      'bae6e591103654ff43ef0de7d1492f6e6df1f955505f6bb2cc52e86fc399a942',
      'https://huggingface.co/tencent/Hy-MT3-1.8B-GGUF/resolve/02969629feae5b30a9c084179517a5de188f8862/Hy-MT3-1.8B-Q4_K_M.gguf',
    ),
  ]);

  static final _hymtLanguages =
      'af am ar as az ba be bg bn bo ca ceb ckb cs cy da de el en eo es et eu fa fi fr ga gd gl gu he hi hr ht hu hy id is it ja jv ka kk km kn ko ku ky lb lo lt lv mg mk ml mn mr ms mt my nb ne nl nn or pa pl ps pt ro ru sa sd si sk sl so sq sr su sv sw ta te tg th tk tl tr tt ug uk ur uz vi war yi yue zh'
          .split(' ')
          .toSet();

  /// Firefox's own name for a language.
  static String _firefoxCode(String tag) {
    final p = primaryLanguage(tag)!;
    return switch (p) {
      'zh' =>
        RegExp('hant|tw|hk', caseSensitive: false).hasMatch(tag)
            ? 'zh-Hant'
            : 'zh-Hans',
      'no' => 'nb',
      _ => p,
    };
  }

  /// What has to be on the phone for [model] to translate [from] into [to];
  /// null when it can't. Firefox goes through English between two others.
  List<ModelPack>? packs(TranslationModel model, String from, String to) {
    final a = primaryLanguage(from)!, b = primaryLanguage(to)!;
    if (a == b) return null;
    if (model == TranslationModel.hymt) {
      bool knows(String l) => _hymtLanguages.contains(l == 'no' ? 'nb' : l);
      return knows(a) && knows(b) ? const [hymt] : null;
    }
    final out = [
      if (a != 'en') _firefox['${_firefoxCode(from)}>en'],
      if (b != 'en') _firefox['en>${_firefoxCode(to)}'],
    ];
    return out.contains(null) ? null : out.cast<ModelPack>();
  }

  Iterable<ModelPack> all(TranslationModel model) =>
      model == TranslationModel.hymt ? const [hymt] : _firefox.values;

  int languageCount(TranslationModel model) => model == TranslationModel.hymt
      ? _hymtLanguages.length
      : {
          for (final p in _firefox.values) ?p.from,
          for (final p in _firefox.values) ?p.to,
        }.length;
}
