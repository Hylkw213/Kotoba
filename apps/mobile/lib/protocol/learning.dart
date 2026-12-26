// Language learning (#325): what the phone reads of a book's translation,
// its words and the dictionary. Pure Dart.

/// Text beside a book: another edition matched to it, or a machine
/// translation (`GET /api/docs/{id}/reference/text`).
class ReferenceText {
  const ReferenceText({
    required this.language,
    required this.machine,
    required this.matches,
    this.filledIn = const {},
  });
  final String language;
  final bool machine;

  /// Sentences the other edition lacks, translated by a machine instead.
  final Set<String> filledIn;

  /// Whether the translation of [sentenceId] is a machine's.
  bool isMachines(String sentenceId) =>
      machine || filledIn.contains(sentenceId);

  /// The sentences of the book that belong together, and their translation.
  final List<({List<String> sentences, String text})> matches;

  factory ReferenceText.fromJson(Map<String, dynamic> j) => ReferenceText(
    language: (j['language'] as String?) ?? 'en',
    machine: j['kind'] == 'translation',
    matches: [
      for (final m in (j['matches'] as List? ?? const []))
        if (m is List && m.length > 2 && m[0] is List && m[2] is String)
          if ((m[0] as List).isNotEmpty && (m[2] as String).isNotEmpty)
            (
              sentences: (m[0] as List).whereType<String>().toList(),
              text: m[2] as String,
            ),
    ],
    filledIn: _filledIn(j),
  );

  /// The shape [ReferenceText.fromJson] reads.
  Map<String, dynamic> toJson() => {
    'language': language,
    'kind': machine ? 'translation' : 'edition',
    'matches': [
      for (final m in matches) [m.sentences, const <String>[], m.text, null],
    ],
    'filled_in': filledIn.toList(),
  };

  static Set<String> _filledIn(Map<String, dynamic> j) {
    if (j['kind'] == 'translation') return const {};
    // A saved text; the computer's has the other book's sentences instead.
    if (j['filled_in'] case final List ids) return {...ids.whereType<String>()};
    final matches = [
      for (final m in (j['matches'] as List? ?? const []))
        if (m is List && m.length > 2 && m[0] is List && m[1] is List) m,
    ];
    // Saved by an older version, which left those out of every match.
    if (matches.every((m) => (m[1] as List).isEmpty)) return const {};
    return {
      for (final m in matches)
        if ((m[1] as List).isEmpty && m[2] is String && m[2] != '')
          ...(m[0] as List).whereType<String>(),
    };
  }
}

/// A word in a sentence; [start] and [end] count code points into it.
class WordToken {
  const WordToken(this.start, this.end, this.lemma, this.reading, [this.mark]);
  final int start, end;
  final String lemma;
  final String? reading;

  /// A Japanese word's level ("N3"), or "name".
  final String? mark;
}

/// The words of a chapter's sentences (`GET /api/docs/{id}/words`).
Map<String, List<WordToken>> chapterWordsFromJson(Map<String, dynamic> j) {
  final lemmas = (j['lemmas'] as List? ?? const []).cast<String>();
  final sentences = j['sentences'] as Map<String, dynamic>? ?? const {};
  return {
    for (final e in sentences.entries)
      e.key: [
        for (final t in (e.value as List? ?? const []))
          if (t is List && t.length > 2 && (t[2] as int) < lemmas.length)
            WordToken(
              t[0] as int,
              t[1] as int,
              lemmas[t[2] as int],
              t.length > 3 ? t[3] as String? : null,
              t.length > 4 ? t[4] as String? : null,
            ),
      ],
  };
}

/// The word at code point [offset] of a sentence, null between words.
WordToken? tokenAt(List<WordToken>? tokens, int offset) {
  for (final t in tokens ?? const <WordToken>[]) {
    if (offset >= t.start && offset < t.end) return t;
  }
  return null;
}

/// What belongs to one of a word's meanings.
class Sense {
  const Sense({this.notes = const [], this.use, this.example});
  final List<String> notes;

  /// "transitive" or "intransitive".
  final String? use;

  /// A sentence with it, and its translation.
  final (String, String)? example;

  static Sense fromJson(Object? j) {
    if (j is! Map) return const Sense();
    final e = j['example'];
    return Sense(
      notes: (j['notes'] as List? ?? const []).whereType<String>().toList(),
      use: j['use'] as String?,
      example: e is List && e.length > 1 && e[0] is String && e[1] is String
          ? (e[0] as String, e[1] as String)
          : null,
    );
  }
}

class DictionaryEntry {
  const DictionaryEntry(
    this.word,
    this.reading,
    this.kind,
    this.meanings, {
    this.form,
    this.also = const [],
    this.ipa,
    this.gender,
    this.senses = const [],
    List<String>? brief,
    this.short = const [],
  }) : _brief = brief;
  final String word;
  final String? reading, kind;
  final List<String> meanings;

  /// The word in a few translations: "history", "story".
  List<String> get brief => _brief ?? meanings.take(3).toList();

  /// Null from an older computer.
  final List<String>? _brief;

  /// Each of [meanings] in a word or two; empty from an older computer.
  final List<String> short;

  /// Which form of [word] the text has: "past participle".
  final String? form;

  /// How a Japanese word is written in kanji.
  final List<String> also;
  final String? ipa, gender;

  /// One for each of [meanings], when the dictionary has them.
  final List<Sense> senses;

  /// "verb (ichidan), transitive"; a noun's gender.
  String get kindText {
    var k = kind;
    if (k != null) {
      final group = RegExp('^(Ichidan|Godan) verb').firstMatch(k)?.group(1);
      if (group != null) k = 'verb (${group.toLowerCase()})';
      if (k.startsWith('adjective') && k.contains('ending in')) k = 'adjective';
    }
    return [?k, ?gender, ?senses.firstOrNull?.use].join(', ');
  }

  /// With meaning [i] first.
  DictionaryEntry _first(int i) {
    List<T> top<T>(List<T> l) =>
        l.length <= i ? l : [l[i], ...l.take(i), ...l.skip(i + 1)];
    final meant = (short.length > i ? short : meanings)[i];
    String bare(String s) => s.toLowerCase().replaceFirst('to ', '');
    final said = meant.split(', ').map(bare).toSet();
    return DictionaryEntry(
      word,
      reading,
      kind,
      top(meanings),
      short: top(short),
      // "to put, place" is in front; none of it a second time.
      brief: [
        meant,
        for (final b in brief)
          if (!said.contains(bare(b)) && b != meant) b,
      ].take(4).toList(),
      form: form,
      also: also,
      ipa: ipa,
      gender: gender,
      senses: top(senses),
    );
  }

  /// [entries] with meaning [n] (counted through all of them) on top.
  static List<DictionaryEntry> hereFirst(
    List<DictionaryEntry> entries,
    int? n,
  ) {
    var left = n ?? -1;
    if (left < 0) return entries;
    for (final (i, e) in entries.indexed) {
      if (left < e.meanings.length) {
        return [e._first(left), ...entries.take(i), ...entries.skip(i + 1)];
      }
      left -= e.meanings.length;
    }
    return entries;
  }

  /// The entries worth a line: not a town that is called the same, nor
  /// "historiar" when the text has "historia" ([surface]).
  static List<DictionaryEntry> worthALine(
    List<DictionaryEntry> entries,
    String surface,
  ) {
    final first = entries.firstOrNull;
    if (first == null) return entries;
    final itself = first.word.toLowerCase() == surface.toLowerCase();
    return [
      first,
      for (final e in entries.skip(1))
        if (e.kind != 'name' &&
            e.kind != 'character' &&
            (!itself || e.word == first.word))
          e,
    ].take(3).toList();
  }

  static List<DictionaryEntry> listFromJson(Object? j) => [
    for (final e in (j as List? ?? const []))
      if (e is Map)
        DictionaryEntry(
          (e['word'] as String?) ?? '',
          e['reading'] as String?,
          e['kind'] as String?,
          (e['meanings'] as List? ?? const []).whereType<String>().toList(),
          brief: (e['brief'] as List?)?.whereType<String>().toList(),
          short: (e['short'] as List? ?? const []).whereType<String>().toList(),
          form: e['form'] as String?,
          also: (e['also'] as List? ?? const []).whereType<String>().toList(),
          ipa: e['ipa'] as String?,
          gender: e['gender'] as String?,
          senses: [
            for (final s in (e['senses'] as List? ?? const []))
              Sense.fromJson(s),
          ],
        ),
  ];
}

/// A Chinese character in a word.
class WordCharacter {
  const WordCharacter(this.char, this.sounds, this.meanings);
  final String char;

  /// Pinyin, or the Japanese readings.
  final List<String> sounds;
  final List<String> meanings;

  static List<WordCharacter> listFromJson(Object? j) => [
    for (final c in (j as List? ?? const []))
      if (c is Map)
        WordCharacter((c['char'] as String?) ?? '', [
          ...(c['sounds'] as List? ?? const []).whereType<String>(),
          ...(c['native'] as List? ?? const []).whereType<String>(),
        ], (c['meanings'] as List? ?? const []).whereType<String>().toList()),
  ];
}

/// The word of a translation that says the word looked up
/// (`POST /api/words/in-sentence`).
class SaidHere {
  const SaidHere({
    required this.before,
    required this.word,
    required this.after,
    required this.sure,
    this.meaning,
  });
  final String before, word, after;

  /// The dictionary agrees.
  final bool sure;

  /// Which of the meanings that were sent it is.
  final int? meaning;

  factory SaidHere.fromJson(Map<String, dynamic> j) => SaidHere(
    before: (j['before'] as String?) ?? '',
    word: (j['word'] as String?) ?? '',
    after: (j['after'] as String?) ?? '',
    sure: j['sure'] == true,
    meaning: j['meaning'] as int?,
  );
}

/// A word of the user's list (`GET /api/words`).
class SavedWord {
  const SavedWord({
    required this.language,
    required this.lemma,
    required this.known,
    this.saved = true,
    this.reading,
    this.definition,
    this.note,
    this.sentence,
    this.reference,
    this.documentId,
    this.documentTitle,
  });
  final String language, lemma;
  final bool known, saved;
  final String? reading, definition, note, sentence, reference;
  final String? documentId, documentTitle;

  factory SavedWord.fromJson(Map<String, dynamic> j) => SavedWord(
    language: (j['language'] as String?) ?? '',
    lemma: (j['lemma'] as String?) ?? '',
    known: j['status'] == 'known',
    saved: j['saved'] != false,
    reading: j['reading'] as String?,
    definition: j['definition'] as String?,
    note: j['note'] as String?,
    sentence: j['sentence'] as String?,
    reference: j['reference'] as String?,
    documentId: j['document_id'] as String?,
    documentTitle: j['document_title'] as String?,
  );

  Map<String, dynamic> toJson() => {
    'language': language,
    'lemma': lemma,
    'status': known ? 'known' : 'learning',
    'saved': saved,
    'reading': reading,
    'definition': definition,
    'note': note,
    'sentence': sentence,
    'reference': reference,
    'document_id': documentId,
    'document_title': documentTitle,
  };
}

/// What the computer's dictionary says about a word.
class WordLookup {
  const WordLookup({
    required this.entries,
    required this.parts,
    this.phrases = const [],
    this.saved,
    this.dictionaryInstalled = false,
    this.dictionaryLanguage,
    this.form,
    this.mark,
    this.characters = const [],
  });
  final List<DictionaryEntry> entries;

  /// The language the meanings are in.
  final String? dictionaryLanguage;

  /// Which form it is: "polite, past" (Japanese).
  final String? form;
  final String? mark;
  final List<WordCharacter> characters;

  /// What an unknown Chinese or Japanese word is made of.
  final List<DictionaryEntry> parts;

  /// Sayings and longer words it is part of in its sentence.
  final List<DictionaryEntry> phrases;
  final SavedWord? saved;
  final bool dictionaryInstalled;

  factory WordLookup.fromJson(Map<String, dynamic> j) => WordLookup(
    entries: DictionaryEntry.listFromJson(j['entries']),
    parts: DictionaryEntry.listFromJson(j['parts']),
    phrases: DictionaryEntry.listFromJson(j['phrases']),
    saved: j['saved'] is Map<String, dynamic>
        ? SavedWord.fromJson(j['saved'] as Map<String, dynamic>)
        : null,
    dictionaryInstalled:
        (j['dictionary'] as Map<String, dynamic>?)?['installed'] == true,
    dictionaryLanguage:
        (j['dictionary'] as Map<String, dynamic>?)?['language'] as String?,
    form: j['form'] as String?,
    mark: j['mark'] as String?,
    characters: WordCharacter.listFromJson(j['characters']),
  );

  /// The first meanings, as they are saved with the word; [entries] in the
  /// order they are shown in.
  String? short([List<DictionaryEntry>? shown]) {
    final from = entries.isNotEmpty ? shown ?? entries : parts;
    if (from.isEmpty) return null;
    // "five" the number and "five" the noun are one line; and only of this
    // word: "era" is a form of ser before it is an age.
    final said = <String>{};
    final lines = [
      for (final e
          in from
              .where((e) => entries.isEmpty || e.word == from.first.word)
              .take(2))
        [
          for (final b in e.brief)
            if (said.add(b.toLowerCase().replaceFirst(RegExp('^to '), ''))) b,
        ].join(', '),
    ];
    return lines.where((l) => l.isNotEmpty).join('\n');
  }
}

/// "es-MX" -> "es": languages are compared by this alone.
String? primaryLanguage(String? tag) => tag == null || tag.isEmpty
    ? null
    : tag.split(RegExp('[-_]')).first.toLowerCase();

enum ReferenceStatus { waiting, running, ready, failed }

/// Where the text beside a book stands (`GET /api/docs/{id}/reference`):
/// another edition being matched to it, or a machine translation being made.
class ReferenceState {
  const ReferenceState({
    required this.docId,
    required this.language,
    required this.status,
    this.bookId,
    this.bookTitle,
    this.machine = false,
    this.stage,
    this.percent,
    this.error,
    this.covered,
  });
  final String docId;

  /// The language it is in.
  final String language;
  final ReferenceStatus status;

  /// The other book, null for a machine translation (or a deleted book).
  final String? bookId, bookTitle;
  final bool machine;

  /// `downloading`, `matching` or `translating`, while running.
  final String? stage;
  final double? percent;
  final String? error;

  /// The share of the book's sentences that have a match, 0-1.
  final double? covered;

  bool get isBusy =>
      status == ReferenceStatus.waiting || status == ReferenceStatus.running;

  static ReferenceState? fromJson(Object? j) {
    if (j is! Map<String, dynamic>) return null;
    return ReferenceState(
      docId: j['document_id'] as String,
      language: (j['language'] as String?) ?? 'en',
      status: ReferenceStatus.values.firstWhere(
        (s) => s.name == j['status'],
        orElse: () => ReferenceStatus.waiting,
      ),
      bookId: j['reference_document_id'] as String?,
      bookTitle: j['reference_title'] as String?,
      machine: j['kind'] == 'translation',
      stage: j['stage'] as String?,
      percent: (j['pct'] as num?)?.toDouble(),
      error: j['error'] as String?,
      covered: (j['covered'] as num?)?.toDouble(),
    );
  }
}

/// A model that matches (`matcher`) or translates (`translator`) books.
class LearningAsset {
  const LearningAsset({
    required this.id,
    required this.downloaded,
    required this.sizeMb,
    this.license,
  });
  final String id;
  final bool downloaded;
  final double sizeMb;
  final String? license;

  factory LearningAsset.fromJson(Map<String, dynamic> j) => LearningAsset(
    id: j['id'] as String,
    downloaded: j['downloaded'] == true,
    sizeMb: (j['size_mb'] as num?)?.toDouble() ?? 0,
    license: j['license'] as String?,
  );
}

/// The dictionary that explains a language's words, there or not.
class DictionaryChoice {
  const DictionaryChoice({
    required this.language,
    required this.installed,
    required this.name,
    this.sizeMb,
  });

  /// The language it explains them in.
  final String language;
  final bool installed;
  final String name;
  final double? sizeMb;

  factory DictionaryChoice.fromJson(Map<String, dynamic> j) => DictionaryChoice(
    language: j['language'] as String,
    installed: j['installed'] == true,
    name: (j['name'] as String?) ?? '',
    sizeMb: (j['size_mb'] as num?)?.toDouble(),
  );
}

typedef DictionaryProgress = ({bool installed, double? percent, String? error});

/// What stands around a word, for a text too long to show whole ([most]
/// characters; null: all of it): whole words, with "…" where it is cut.
(String, String) clipAround(String before, String after, int? most) {
  if (most == null || before.length + after.length <= most) {
    return (before, after);
  }
  final half = most ~/ 2;
  final left = most - after.length > half ? most - after.length : half;
  final right = most - before.length > half ? most - before.length : half;
  // Back to a space, when there is one near (Chinese and Japanese have none).
  return (
    before.length <= left
        ? before
        : '…${before.substring(before.length - left).replaceFirst(RegExp(r'^\S{0,15}\s'), '')}',
    after.length <= right
        ? after
        : '${after.substring(0, right).replaceFirst(RegExp(r'\s\S{0,15}$'), '')}…',
  );
}
