/// The Prepare sheet's arithmetic, the same as the desktop's Prepare dialog
/// (`apps/web/src/lib/prepareEstimate.ts`, `language.ts`): how much audio a
/// book still needs, about how long a voice model takes to make it on the
/// computer, and which voices speak the book's language.
library;

import '../protocol/models.dart';

/// The speaking rate the player's clock uses.
const wordsPerMinute = 155;

/// Seconds of audio still to make, at normal speed, or null without a word count.
double? remainingAudioSeconds(int? totalWords, {double fractionDone = 0}) {
  if (totalWords == null || totalWords <= 0) return null;
  final left = (1 - fractionDone).clamp(0.0, 1.0);
  return totalWords / wordsPerMinute * 60 * left;
}

/// Seconds [model] would take to make [audioSeconds] of audio, or null when
/// either is unknown.
double? prepareSeconds(double? audioSeconds, VoiceModel model) {
  final x = model.speedX;
  if (audioSeconds == null || x == null || x <= 0) return null;
  return audioSeconds / x;
}

/// Rounded the way a person would say it: "about 5 min", "about 2 h",
/// "about 3 days".
String? formatEstimate(double? seconds) {
  if (seconds == null || !seconds.isFinite || seconds < 0) return null;
  final mins = seconds / 60;
  if (mins < 1) return 'under a minute';
  if (mins < 55) {
    final step = mins < 10 ? 1 : 5;
    final n = (mins / step).round() * step;
    return 'about ${n < 1 ? 1 : n} min';
  }
  final hours = mins / 60;
  if (hours < 10) {
    final half = (hours * 2).round() / 2;
    return 'about ${half % 1 == 0 ? half.toStringAsFixed(0) : half.toStringAsFixed(1)} h';
  }
  if (hours < 36) return 'about ${hours.round()} h';
  return 'about ${(hours / 24).round()} days';
}

/// Codes the voice models call by another code (as the api's
/// doc_language.py).
const _aliases = {'nb': 'no', 'nn': 'no', 'iw': 'he'};

/// "pt-BR" -> "pt", "nb" -> "no"; null/"" -> null.
String? primaryLanguage(String? tag) {
  if (tag == null || tag.isEmpty) return null;
  final p = tag.replaceAll('_', '-').split('-').first.toLowerCase();
  if (p.isEmpty) return null;
  return _aliases[p] ?? p;
}

const _rightToLeft = {'ar', 'fa', 'he', 'ur', 'yi', 'ps', 'sd', 'ug', 'dv'};

/// Whether [language] is written from right to left (the desktop's
/// `textDirection` in lib/learning.ts).
bool isRightToLeft(String? language) =>
    _rightToLeft.contains(primaryLanguage(language));

/// ISO 639-1: every two-letter code that names a language.
const _iso639_1 = {
  'aa', 'ab', 'ae', 'af', 'ak', 'am', 'an', 'ar', 'as', 'av', 'ay', 'az', //
  'ba', 'be', 'bg', 'bh', 'bi', 'bm', 'bn', 'bo', 'br', 'bs', 'ca', 'ce',
  'ch', 'co', 'cr', 'cs', 'cu', 'cv', 'cy', 'da', 'de', 'dv', 'dz', 'ee',
  'el', 'en', 'eo', 'es', 'et', 'eu', 'fa', 'ff', 'fi', 'fj', 'fo', 'fr',
  'fy', 'ga', 'gd', 'gl', 'gn', 'gu', 'gv', 'ha', 'he', 'hi', 'ho', 'hr',
  'ht', 'hu', 'hy', 'hz', 'ia', 'id', 'ie', 'ig', 'ii', 'ik', 'io', 'is',
  'it', 'iu', 'ja', 'jv', 'ka', 'kg', 'ki', 'kj', 'kk', 'kl', 'km', 'kn',
  'ko', 'kr', 'ks', 'ku', 'kv', 'kw', 'ky', 'la', 'lb', 'lg', 'li', 'ln',
  'lo', 'lt', 'lu', 'lv', 'mg', 'mh', 'mi', 'mk', 'ml', 'mn', 'mr', 'ms',
  'mt', 'my', 'na', 'nb', 'nd', 'ne', 'ng', 'nl', 'nn', 'no', 'nr', 'nv',
  'ny', 'oc', 'oj', 'om', 'or', 'os', 'pa', 'pi', 'pl', 'ps', 'pt', 'qu',
  'rm', 'rn', 'ro', 'ru', 'rw', 'sa', 'sc', 'sd', 'se', 'sg', 'si', 'sk',
  'sl', 'sm', 'sn', 'so', 'sq', 'sr', 'ss', 'st', 'su', 'sv', 'sw', 'ta',
  'te', 'tg', 'th', 'ti', 'tk', 'tl', 'tn', 'to', 'tr', 'ts', 'tt', 'tw',
  'ty', 'ug', 'uk', 'ur', 'uz', 've', 'vi', 'vo', 'wa', 'wo', 'xh', 'yi',
  'yo', 'za', 'zh', 'zu',
};

/// Three-letter codes (ISO 639-2, both forms) of languages that have a
/// two-letter one: EPUBs use both. The ones textpipe maps
/// (`_LANG_3_TO_2`), and more.
const _iso639_2 = {
  'afr': 'af', 'alb': 'sq', 'amh': 'am', 'ara': 'ar', 'arm': 'hy', //
  'aze': 'az', 'baq': 'eu', 'bel': 'be', 'ben': 'bn', 'bos': 'bs',
  'bul': 'bg', 'bur': 'my', 'cat': 'ca', 'ces': 'cs', 'chi': 'zh',
  'cym': 'cy', 'cze': 'cs', 'dan': 'da', 'deu': 'de', 'dut': 'nl',
  'ell': 'el', 'eng': 'en', 'epo': 'eo', 'est': 'et', 'eus': 'eu',
  'fas': 'fa', 'fin': 'fi', 'fra': 'fr', 'fre': 'fr', 'geo': 'ka',
  'ger': 'de', 'gle': 'ga', 'glg': 'gl', 'gre': 'el', 'guj': 'gu',
  'hau': 'ha', 'heb': 'he', 'hin': 'hi', 'hrv': 'hr', 'hun': 'hu',
  'hye': 'hy', 'ibo': 'ig', 'ice': 'is', 'ind': 'id', 'isl': 'is',
  'ita': 'it', 'jpn': 'ja', 'kan': 'kn', 'kat': 'ka', 'kaz': 'kk',
  'khm': 'km', 'kor': 'ko', 'lao': 'lo', 'lat': 'la', 'lav': 'lv',
  'lit': 'lt', 'ltz': 'lb', 'mac': 'mk', 'mal': 'ml', 'mar': 'mr',
  'may': 'ms', 'mkd': 'mk', 'mlt': 'mt', 'mon': 'mn', 'msa': 'ms',
  'mya': 'my', 'nep': 'ne', 'nld': 'nl', 'nno': 'nn', 'nob': 'nb',
  'nor': 'no', 'pan': 'pa', 'per': 'fa', 'pol': 'pl', 'por': 'pt',
  'ron': 'ro', 'rum': 'ro', 'rus': 'ru', 'sin': 'si', 'slk': 'sk',
  'slo': 'sk', 'slv': 'sl', 'som': 'so', 'spa': 'es', 'sqi': 'sq',
  'srp': 'sr', 'swa': 'sw', 'swe': 'sv', 'swh': 'sw', 'tam': 'ta',
  'tat': 'tt', 'tel': 'te', 'tgl': 'tl', 'tha': 'th', 'tur': 'tr',
  'ukr': 'uk', 'urd': 'ur', 'uzb': 'uz', 'vie': 'vi', 'wel': 'cy',
  'xho': 'xh', 'yid': 'yi', 'yor': 'yo', 'zho': 'zh', 'zul': 'zu',
};

/// [tag] when it names a language, with a three-letter code made two
/// ("eng-GB" -> "en-GB"); null for one that names none: "und", "mul",
/// "zxx", a private or mistyped code, or a word. A book with such a tag is
/// read as one of unknown language (#188).
String? spokenLanguage(String? tag) {
  if (tag == null) return null;
  final parts = tag.trim().replaceAll('_', '-').split('-');
  var p = parts.first.toLowerCase();
  p = _iso639_2[p] ?? p;
  if (!_iso639_1.contains(p) && !_aliases.containsKey(p)) return null;
  return [p, ...parts.skip(1)].join('-');
}

/// Same language, by primary subtag alone: an English book read by a
/// British voice is not a mismatch.
bool sameLanguage(String? a, String? b) {
  final pa = primaryLanguage(a);
  return pa != null && pa == primaryLanguage(b);
}

const _names = {
  'ar': 'Arabic',
  'cs': 'Czech',
  'da': 'Danish',
  'de': 'German',
  'el': 'Greek',
  'en': 'English',
  'es': 'Spanish',
  'fi': 'Finnish',
  'fr': 'French',
  'he': 'Hebrew',
  'hi': 'Hindi',
  'hu': 'Hungarian',
  'id': 'Indonesian',
  'it': 'Italian',
  'ja': 'Japanese',
  'ko': 'Korean',
  'nl': 'Dutch',
  'no': 'Norwegian',
  'pl': 'Polish',
  'pt': 'Portuguese',
  'ro': 'Romanian',
  'ru': 'Russian',
  'sv': 'Swedish',
  'sw': 'Swahili',
  'th': 'Thai',
  'tr': 'Turkish',
  'uk': 'Ukrainian',
  'vi': 'Vietnamese',
  'zh': 'Chinese',
};

/// "nl-NL" -> "Dutch"; the tag itself for a language not listed.
String languageName(String tag) => _names[primaryLanguage(tag)] ?? tag;

/// The languages to choose from, by name, with [extra] among them.
List<String> languageChoices([Iterable<String?> extra = const []]) =>
    {..._names.keys, for (final t in extra) ?primaryLanguage(t)}.toList()
      ..sort((a, b) => languageName(a).compareTo(languageName(b)));

/// [engine]'s voices that can read a book in [language] (all of them when
/// it is unknown).
List<EngineVoice> voicesFor(EngineInfo? engine, String? language) {
  final all = engine?.voices ?? const <EngineVoice>[];
  if (language == null) return all;
  return [
    for (final v in all)
      if (sameLanguage(v.language, language)) v,
  ];
}

/// Whether [model] speaks [language]: a voice of its running engine does,
/// or its catalog lists the language.
bool modelSpeaks(VoiceModel model, EngineInfo? engine, String? language) {
  if (language == null) return true;
  if (voicesFor(engine, language).isNotEmpty) return true;
  return model.languages.any((l) => sameLanguage(l, language));
}

/// A voice's name, with its language when another voice in [all] has the
/// same name (VoxCPM2's Clara speaks American and British English).
String voiceName(EngineVoice v, List<EngineVoice> all) {
  final twin = all.any((o) => o.id != v.id && o.name == v.name);
  return twin && v.languageLabel != null
      ? '${v.name} (${v.languageLabel})'
      : v.name;
}
