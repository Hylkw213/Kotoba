import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'package:flutter/foundation.dart';
import 'package:path/path.dart' as p;
import 'package:shared_preferences/shared_preferences.dart';

import '../player/text_source.dart' show readTextSidecar;
import '../protocol/book_text.dart';
import '../protocol/learning.dart';
import '../protocol/text_models.dart';
import '../storage/json_file.dart';
import '../translate/engines.dart';
import '../translate/model_store.dart';
import '../translate/models.dart';
import 'local_books.dart';

/// How a book is being translated on this phone.
class BookTranslation {
  const BookTranslation({
    required this.model,
    required this.from,
    required this.to,
    this.whole = false,
  });
  final TranslationModel model;
  final String from, to;

  /// All of it in one go, else a stretch ahead of where the reader is.
  final bool whole;

  Map<String, dynamic> toJson() => {
    'model': model.name,
    'from': from,
    'to': to,
    'whole': whole,
  };

  static BookTranslation? fromJson(Object? j) {
    if (j is! Map) return null;
    final model = TranslationModel.values.asNameMap()[j['model']];
    final from = j['from'], to = j['to'];
    if (model == null || from is! String || to is! String) return null;
    return BookTranslation(
      model: model,
      from: from,
      to: to,
      whole: j['whole'] == true,
    );
  }
}

/// The sentences of a book that are read, in reading order, with their text.
List<({String id, String text})> sentencesOf(
  List<TextChunk> chunks,
  BookText book,
) {
  final parts = <String, List<String>>{};
  for (final c in chunks) {
    if (c.skipped || c.charStart < 0) continue;
    final runes = c.text.runes.toList();
    for (final id in c.sentenceIds) {
      final r = book.sentences[id];
      if (r == null) continue;
      final from = (r.start - c.charStart).clamp(0, runes.length);
      final to = (r.end - c.charStart).clamp(from, runes.length);
      final text = String.fromCharCodes(runes, from, to).trim();
      if (text.isNotEmpty) (parts[id] ??= []).add(text);
    }
  }
  return [
    for (final e in parts.entries)
      (id: e.key, text: e.value.join(' ').replaceAll(RegExp(r'\s+'), ' ')),
  ];
}

/// Where sentence [id] is among those translated ([index]): itself, or when
/// it is in a part that isn't read, the first one after it.
int placeAmong(Map<String, int> index, String? id) {
  if (id == null) return 0;
  if (index[id] case final at?) return at;
  int? number(String s) => int.tryParse(s.split(':s').last);
  final n = number(id);
  if (n == null) return 0;
  for (final e in index.entries) {
    if ((number(e.key) ?? -1) >= n) return e.value;
  }
  return 0;
}

/// Which sentences to do next: from [place] on, no further than [ahead]
/// sentences unless that is null; then those before it. Empty when done.
List<int> nextToTranslate(
  int count,
  bool Function(int) done, {
  required int place,
  required int batch,
  int? ahead,
}) {
  final out = <int>[];
  final end = ahead == null ? count : (place + ahead).clamp(0, count);
  for (var i = place; i < end && out.length < batch; i++) {
    if (!done(i)) out.add(i);
  }
  if (ahead == null) {
    for (var i = 0; i < place && out.length < batch; i++) {
      if (!done(i)) out.add(i);
    }
  }
  return out;
}

/// Translates the phone's own books on the phone, with the model the user
/// chose. One book at a time: the one that was opened or asked for last.
class PhoneTranslation extends ChangeNotifier {
  PhoneTranslation({
    required this._prefs,
    required this.books,
    required this.store,
    required this.host,
    required this.temp,
    required Future<String> Function() catalog,
    this.engine = openEngine,
  }) : _catalogText = catalog {
    store.addListener(notifyListeners);
    books.addListener(_onBooks);
  }
  final SharedPreferences _prefs;
  final LocalBooks books;
  final ModelStore store;

  /// What this phone has; see `translationHost`.
  final Future<({String programs, int? memory, int? free})?> Function() host;
  final Future<Directory> Function() temp;
  final Future<String> Function() _catalogText;

  /// Test seam.
  final TranslationEngine Function(
    TranslationModel model, {
    required List<ModelPack> packs,
    required ModelStore store,
    required String to,
    required String programs,
    required Directory temp,
  })
  engine;

  /// The sentence the reader of a book is at (set by the player).
  String? Function(String docId)? placeOf;

  static const ahead = 120;
  static const _modelKey = 'phone_translation.model';
  static const _toKey = 'phone_translation.to';

  TranslationCatalog? catalog;

  /// The phone's memory and free space; null until [load], or not known.
  int? memory, free;
  String? _programs;

  /// False where the engines are missing (another kind of phone or build).
  bool get available => _programs != null;

  Future<void> load() async {
    catalog ??= TranslationCatalog.fromJson(await _catalogText());
    final h = await host();
    if (h != null &&
        File(p.join(h.programs, 'libkotoba_bergamot.so')).existsSync()) {
      _programs = h.programs;
    }
    memory = h?.memory;
    free = h?.free;
    notifyListeners();
  }

  /// The model for new translations.
  TranslationModel get model =>
      TranslationModel.values.asNameMap()[_prefs.getString(_modelKey)] ??
      TranslationModel.firefox;
  Future<void> setModel(TranslationModel m) async {
    await _prefs.setString(_modelKey, m.name);
    notifyListeners();
  }

  /// The language to translate into.
  String get to => _prefs.getString(_toKey) ?? 'en';
  Future<void> setTo(String language) async {
    await _prefs.setString(_toKey, language);
    notifyListeners();
  }

  MemoryFit fit(TranslationModel m) => memoryFit(m, memory);

  /// Storage taken by [m], in all its languages.
  int bytesOf(TranslationModel m) => (catalog?.all(m) ?? const <ModelPack>[])
      .fold(0, (n, k) => n + store.bytesOf(k));
  int get totalBytes =>
      TranslationModel.values.fold(0, (n, m) => n + bytesOf(m));

  /// Sentences a minute, measured on this phone; null before the first.
  double? speedOf(TranslationModel m) =>
      _prefs.getDouble('phone_translation.speed.${m.name}');

  Future<bool> download(List<ModelPack> packs) async {
    try {
      for (final k in packs) {
        if (!store.has(k) && !await store.download(k)) return false;
      }
      return true;
    } finally {
      await load(); // the free space
    }
  }

  Future<void> delete(ModelPack pack) => _alone(() async {
    final b = active;
    if (b != null && (_packsOf(of(b))?.contains(pack) ?? false)) await _stop();
    await store.delete(pack);
    await load();
  });

  // -- books ---------------------------------------------------------------

  String _folder(String docId) => p.dirname(books.chunksPath(docId));
  File _about(String docId) => File(p.join(_folder(docId), 'translation.json'));
  File _lines(String docId, BookTranslation t) => File(
    p.join(
      _folder(docId),
      'translation-${t.model.name}-${t.from}-${t.to}.jsonl',
    ),
  );

  final _settings = <String, BookTranslation?>{};

  /// A book that is gone takes its translation along; added again, it has none.
  void _onBooks() {
    _settings.removeWhere((id, _) => books.doc(id) == null);
    _kept.removeWhere((id, _) => books.doc(id) == null);
    if (active != null && books.doc(active!) == null) unawaited(_alone(_stop));
  }

  Future<void> _last = Future.value();

  /// One change of what is translated at a time: two at once would both start.
  Future<void> _alone(Future<void> Function() change) {
    final r = _last.then((_) => change());
    _last = r.catchError((Object _) {});
    return r;
  }

  /// How [docId] is translated here; null when it isn't.
  BookTranslation? of(String docId) {
    if (!LocalBooks.owns(docId)) return null;
    return _settings.putIfAbsent(docId, () {
      try {
        final f = _about(docId);
        if (!f.existsSync()) return null;
        return BookTranslation.fromJson(jsonDecode(f.readAsStringSync()));
      } catch (_) {
        return null;
      }
    });
  }

  List<ModelPack>? _packsOf(BookTranslation? t) =>
      t == null ? null : catalog?.packs(t.model, t.from, t.to);

  /// The book being worked on, and how that goes.
  String? active;
  String? error;
  bool working = false;
  int done = 0, total = 0;
  final _made = <String, String>{};
  List<({String id, String text})> _sentences = const [];
  ReferenceText? _reference;

  /// What there is of the [active] book's translation.
  ReferenceText? get reference => _reference;

  /// What there was of the books worked on before it, for those still open,
  /// and whether that is all of it.
  final _kept = <String, ({ReferenceText text, bool all})>{};

  /// What there is of [docId]'s translation, as far as it was read.
  ReferenceText? referenceOf(String docId) =>
      (docId == active ? _reference : null) ?? _kept[docId]?.text;

  /// Translates [docId] like [t], in place of how it was done before. What
  /// another model made is kept, for going back to it.
  Future<void> translate(String docId, BookTranslation t) {
    final ask = ++_asks;
    return _alone(() async {
      if (active == docId) await _stop();
      _kept.remove(docId);
      _settings[docId] = t;
      await _about(docId).writeAsString(jsonEncode(t.toJson()), flush: true);
      if (ask == _asks) await _open(docId);
    });
  }

  /// Takes the translation off [docId], with all that was made of it.
  Future<void> remove(String docId) => _alone(() async {
    if (active == docId) await _stop();
    _kept.remove(docId);
    _settings[docId] = null;
    try {
      await for (final f in Directory(_folder(docId)).list()) {
        if (f is File && p.basename(f.path).startsWith('translation')) {
          await f.delete();
        }
      }
    } catch (_) {}
    notifyListeners();
  });

  int _run = 0;

  /// Counts what was asked for: only the last is started.
  int _asks = 0;
  Future<void>? _loop;

  /// The book was opened: goes on with its translation, if it has one.
  Future<void> open(String docId) async {
    if (of(docId) == null) return;
    final ask = ++_asks;
    return _alone(() async {
      if (ask == _asks) await _open(docId);
    });
  }

  Future<void> _open(String docId) async {
    final t = of(docId);
    if (t == null || (active == docId && error == null)) return;
    if (_kept[docId]?.all ?? false) return; // the other one can go on
    await _stop();
    final run = _run;
    active = docId;
    error = null;
    _loop = _work(docId, t, run);
    notifyListeners();
  }

  Future<void> retry() => _alone(() async {
    final b = active;
    if (b == null) return;
    await _stop();
    await _open(b);
  });

  Future<void> _stop() async {
    _run++;
    await _engine?.close();
    await _loop?.catchError((Object _) {});
    _loop = null;
    if ((active, _reference) case (
      final id?,
      final text?,
    ) when books.doc(id) != null) {
      _kept[id] = (text: text, all: total > 0 && done >= total);
    }
    active = null;
    working = false;
    done = total = 0;
    _made.clear();
    _reference = null;
    notifyListeners();
  }

  TranslationEngine? _engine;

  void _madeChanged(BookTranslation t) {
    _reference = ReferenceText(
      language: t.to,
      machine: true,
      matches: [
        for (final s in _sentences)
          if (_made[s.id] case final text? when text.isNotEmpty)
            (sentences: [s.id], text: text),
      ],
    );
    done = _made.length;
    notifyListeners();
  }

  Future<void> _work(String docId, BookTranslation t, int run) async {
    bool over() => run != _run || books.doc(docId) == null;
    IOSink? out;
    try {
      if (catalog == null || _programs == null) await load();
      final chunks = await readTextSidecar(books.chunksPath(docId));
      if (over()) return;
      if (chunks == null) {
        throw const TranslationFailed("This book's text can't be read.");
      }
      final book = await readJsonFile(
        books.bookTextPath(docId),
        (j) => BookText.fromJson(j as Map<String, dynamic>),
      );
      _sentences = sentencesOf(chunks, book);
      final index = {for (final (i, s) in _sentences.indexed) s.id: i};
      total = _sentences.length;
      final file = _lines(docId, t);
      if (await file.exists()) {
        for (final l in const LineSplitter().convert(
          utf8.decode(await file.readAsBytes(), allowMalformed: true),
        )) {
          try {
            final [id as String, text as String] = jsonDecode(l) as List;
            if (index.containsKey(id)) _made[id] = text;
          } catch (_) {} // cut off when the app was stopped: done again
        }
      }
      if (over()) return;
      _madeChanged(t);
      final packs = _packsOf(t);
      if (_programs == null || packs == null || !packs.every(store.has)) {
        throw TranslationFailed(
          _programs == null
              ? "This phone can't run the translation models."
              : '${t.model.label} is not on this phone any more.',
        );
      }
      out = file.openWrite(mode: FileMode.append)..writeln();
      DateTime? idle;
      while (!over()) {
        final at = placeAmong(index, placeOf?.call(docId));
        final next = nextToTranslate(
          _sentences.length,
          (i) => _made.containsKey(_sentences[i].id),
          place: at,
          batch: _engine?.batch ?? 1,
          ahead: t.whole ? null : ahead,
        );
        if (next.isEmpty) {
          if (working) {
            working = false;
            idle = DateTime.now();
            notifyListeners();
          }
          if (_made.length >= _sentences.length) return;
          // Far enough ahead: the model's memory is given back meanwhile.
          if (_engine != null &&
              DateTime.now().difference(idle ?? DateTime(0)).inSeconds > 60) {
            await _engine?.close();
            _engine = null;
          }
          await Future<void>.delayed(const Duration(seconds: 2));
          continue;
        }
        if (!working) {
          working = true;
          notifyListeners();
        }
        if (_engine == null) {
          _engine = engine(
            t.model,
            packs: packs,
            store: store,
            to: t.to,
            programs: _programs!,
            temp: await temp(),
          );
          continue; // now with its own batch size
        }
        final clock = Stopwatch()..start();
        final got = await _engine!.translate([
          for (final i in next) _sentences[i].text,
        ]);
        if (over()) return;
        for (final (k, i) in next.indexed) {
          final id = _sentences[i].id;
          _made[id] = got[k];
          // One it couldn't do is tried again the next time.
          if (got[k].isNotEmpty) out.writeln(jsonEncode([id, got[k]]));
        }
        await out.flush();
        _noteSpeed(t.model, next.length, clock.elapsed);
        _madeChanged(t);
      }
    } on TranslationFailed catch (e) {
      if (!over()) {
        error = e.message;
        debugPrint('translation: ${e.message} ${e.detail}');
      }
    } catch (e) {
      if (!over()) {
        error = e is FileSystemException
            ? "The translation couldn't be saved. There may be no space left."
            : 'The translation stopped.';
        debugPrint('translation: $e');
      }
    } finally {
      try {
        await out?.close();
      } catch (_) {}
      await _engine?.close();
      _engine = null;
      if (run == _run) {
        working = false;
        _loop = null;
        notifyListeners();
      }
    }
  }

  void _noteSpeed(TranslationModel m, int sentences, Duration took) {
    if (took.inMilliseconds < 50) return;
    final now = sentences * 60000 / took.inMilliseconds;
    final old = speedOf(m);
    unawaited(
      _prefs.setDouble(
        'phone_translation.speed.${m.name}',
        old == null ? now : old * .8 + now * .2,
      ),
    );
  }

  @override
  void dispose() {
    store.removeListener(notifyListeners);
    books.removeListener(_onBooks);
    _run++;
    unawaited(_engine?.close());
    super.dispose();
  }
}
