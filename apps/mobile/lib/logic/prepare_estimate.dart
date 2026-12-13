/// The Prepare sheet's arithmetic, the same as the desktop's Prepare dialog
/// (`apps/web/src/lib/prepareEstimate.ts`, `language.ts`): how much audio a
/// book still needs, about how long a voice model takes to make it on the
/// computer, and which voices speak the book's language.
library;

import '../protocol/models.dart';

/// The speaking rate the player's clock uses.
const wordsPerMinute = 155;

/// Seconds of audio still to make, or null without a word count.
double? remainingAudioSeconds(
  int? totalWords, {
  double speed = 1,
  double fractionDone = 0,
}) {
  if (totalWords == null || totalWords <= 0) return null;
  final s = speed > 0 ? speed : 1;
  final left = (1 - fractionDone).clamp(0.0, 1.0);
  return totalWords / wordsPerMinute * 60 * left / s;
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
