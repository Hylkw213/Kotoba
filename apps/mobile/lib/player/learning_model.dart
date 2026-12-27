import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'package:flutter/foundation.dart';

import '../protocol/kotoba_api.dart';
import '../protocol/learning.dart';
import '../storage/json_file.dart';
import 'logic/read_along.dart';

/// Where a book's translation is kept: next to its text.
String learningSidecarPath(String textPath) => '$textPath.learning.json';

/// Keeps [reference] next to the text at [textPath]; null takes it away.
Future<void> writeReference(String textPath, ReferenceText? reference) async {
  final f = File(learningSidecarPath(textPath));
  if (reference != null) {
    await f.writeAsString(jsonEncode(reference.toJson()));
  } else if (await f.exists()) {
    await f.delete();
  }
}

/// Language learning for the open book (#325): its translation (kept on the
/// phone once read, so it is there offline) and its words, which only the
/// computer can look up. Owned by the player controller.
class LearningModel extends ChangeNotifier {
  LearningModel({
    required this.docId,
    required this.api,
    required this.language,
    this.textPath,
  });
  final String docId;

  /// Null when the computer is out of reach.
  final KotobaApi? Function() api;

  /// The book's language when it is one the user is learning.
  final String? Function() language;

  /// Where the book's text is saved, if it is.
  final String? textPath;

  /// The translation; null while learning is off for the book.
  ReferenceText? get reference => language() == null ? null : _reference;
  ReferenceText? _reference;

  /// The computer has no voice for the translation's language.
  bool noVoice = false;
  bool _closed = false;
  final _words = <String, Map<String, List<WordToken>>>{};
  final _loading = <String, Future<void>>{};

  /// The book has been read aloud since it was opened. Until then a tap in
  /// the text starts there; from then on it looks the word up.
  bool get began => _began;
  bool _began = false;
  void begin() {
    if (_began) return;
    _began = true;
    _changed();
  }

  bool get canLookUp => language() != null && api() != null;

  /// The newest [load]: an older one can get its answer later.
  int _asked = 0;

  Future<void> load() async {
    final asked = ++_asked;
    final path = textPath == null ? null : learningSidecarPath(textPath!);
    if (path != null && _reference == null) {
      try {
        if (await File(path).exists()) {
          _reference = await readJsonFile(path, _fromJson);
          _changed();
        }
      } catch (_) {}
    }
    final a = api();
    if (a == null) return;
    try {
      final r = await a.getReferenceText(docId);
      if (asked != _asked) return;
      // The same again: the text on screen needn't be laid out anew.
      final other = jsonEncode(r?.toJson()) != jsonEncode(_reference?.toJson());
      if (other) {
        _reference = r;
        _byEntry = null;
        _changed();
      }
      // Only beside a text that is saved: nothing is left behind otherwise.
      if (path != null &&
          (other || !await File(path).exists()) &&
          await File(textPath!).exists()) {
        await writeReference(textPath!, _reference);
      }
    } catch (_) {
      // Offline or an older desktop: the saved one stays.
    }
  }

  Map<String, List<String>>? _byEntry;
  ReadAlongIndex? _index;

  /// The translations that end in part [chunkId] of the text shown.
  List<String> translationsFor(ReadAlongIndex index, String chunkId) {
    final r = reference;
    if (r == null) return const [];
    if (!identical(index, _index) || _byEntry == null) {
      final last = {for (final m in r.matches) m.sentences.last: m.text};
      final entryOf = <String, String>{
        for (final e in index.entries)
          for (final id in e.chunk.sentenceIds)
            if (last.containsKey(id)) id: e.id,
      };
      final out = <String, List<String>>{};
      for (final m in r.matches) {
        final entry = entryOf[m.sentences.last];
        if (entry != null) (out[entry] ??= []).add(m.text);
      }
      _index = index;
      _byEntry = out;
    }
    return _byEntry![chunkId] ?? const [];
  }

  /// The translation of a sentence, null without one.
  String? translationOf(String sentenceId) => matchOf(sentenceId)?.text;

  /// The sentences translated together with [sentenceId], and as what.
  ({List<String> sentences, String text})? matchOf(String sentenceId) =>
      reference?.matches
          .where((m) => m.sentences.contains(sentenceId))
          .firstOrNull;

  /// Other sentences of a chapter with [lemma] in them, whose words are here
  /// already.
  Iterable<String> sentencesWith(
    String chapterId,
    String lemma,
    String except,
  ) sync* {
    for (final e in (_words[chapterId] ?? const {}).entries) {
      if (e.key != except && e.value.any((t) => t.lemma == lemma)) yield e.key;
    }
  }

  /// The words of a sentence; the chapter's are fetched the first time.
  Future<List<WordToken>?> wordsOf(String chapterId, String sentenceId) async {
    await (_loading[chapterId] ??= _fetchWords(chapterId));
    return _words[chapterId]?[sentenceId];
  }

  /// Where the words of a sentence end in it, once they are here.
  Iterable<int>? wordEnds(String chapterId, String sentenceId) =>
      _words[chapterId]?[sentenceId]?.map((t) => t.end);

  /// They are found in another way now (a new dictionary, another language).
  void forgetWords() {
    _found++;
    _words.clear();
    _loading.clear();
  }

  int _found = 0;

  Future<void> _fetchWords(String chapterId) async {
    final found = _found;
    try {
      final w = await api()?.chapterWords(docId, chapterId);
      if (w != null && found == _found) _words[chapterId] = w;
    } finally {
      if (found == _found && !_words.containsKey(chapterId)) {
        unawaited(_loading.remove(chapterId)?.catchError((Object _) {}));
      }
    }
  }

  /// The book's language is one being learned now, or not any more.
  void languageChanged() => _changed();

  void _changed() {
    if (!_closed) notifyListeners();
  }

  @override
  void dispose() {
    _closed = true;
    super.dispose();
  }
}

ReferenceText _fromJson(Object? j) =>
    ReferenceText.fromJson(j as Map<String, dynamic>);
