import 'dart:async';
import 'dart:ui' show PlatformDispatcher;

import 'package:flutter/foundation.dart';

import '../logic/learning_pair.dart';
import '../logic/prepare_estimate.dart';
import '../protocol/kotoba_api.dart';
import '../protocol/learning.dart' show LearningAsset, ReferenceState;
import '../protocol/models.dart';
import '../storage/stores.dart' show UploadItem, UploadStatus;
import 'add_books.dart' show BookFile;
import 'app_state.dart';
import 'upload_manager.dart';

/// What is in one of the two places.
sealed class PairPlace {
  const PairPlace();
}

/// A file on its way to the computer: a [BookPlace] once it is there.
class FilePlace extends PairPlace {
  FilePlace(this.name);
  final String name;

  /// Null until it is copied into the queue.
  UploadItem? item;
  String? problem;

  String? get error =>
      problem ?? (item?.status == UploadStatus.failed ? item!.error : null);
}

class BookPlace extends PairPlace {
  const BookPlace(this.id);
  final String id;
}

/// The translation is made by machine; [language] is null until chosen.
class MachinePlace extends PairPlace {
  const MachinePlace(this.language);
  final String? language;
}

enum PairSide { ours, theirs }

/// A book to learn from and what stands beside it, while they are chosen:
/// the phone's `PairForm`. The files are read in by the computer, so it asks
/// for the library again until they are.
class LearningPairModel extends ChangeNotifier {
  LearningPairModel({
    required this.app,
    required this.uploads,
    DocSummary? book,
    this.fixed = false,
    String? phoneLanguage,
    this.pollEvery = const Duration(seconds: 2),
  }) : _phoneLanguage =
           phoneLanguage ?? PlatformDispatcher.instance.locale.languageCode {
    if (book != null) {
      docs = [book];
      ours = BookPlace(book.id);
    }
    uploads.addListener(_onUploads);
    app.addListener(_onApp);
    unawaited(load());
  }

  final AppState app;
  final UploadManager uploads;
  final Duration pollEvery;
  final String _phoneLanguage;

  /// The book is in Learning and stays: only its translation is chosen.
  final bool fixed;

  PairPlace? ours, theirs;

  /// Chosen without saying which is which: sorted once their languages are
  /// known.
  bool _unsorted = false;

  List<DocSummary> docs = const [];

  /// The library, the settings and the voices have been read.
  bool loaded = false;

  /// The computer's Kotoba can't do this from the phone yet.
  bool tooOld = false;

  List<String>? _readsSetting;
  List<String> get reads => languagesRead(_readsSetting, _phoneLanguage);

  /// The languages a voice on the computer speaks; null when unknown.
  Set<String>? speakable;
  List<LearningAsset> _models = const [];

  /// The translation the chosen book still has from before.
  ReferenceState? _kept;
  String? _keptFor;

  String? problem;
  bool starting = false;
  bool _closed = false;
  bool _loading = false;
  Timer? _poll;

  KotobaApi? get _api => app.isConnected ? app.api : null;

  DocSummary? _doc(PairPlace? p) =>
      p is BookPlace ? docs.where((d) => d.id == p.id).firstOrNull : null;
  DocSummary? get ourBook => _doc(ours);
  DocSummary? get theirBook => _doc(theirs);

  /// The language learned from; null while it isn't known.
  String? get language =>
      ourBook?.isReady ?? false ? primaryLanguage(ourBook!.language) : null;

  bool get isEmpty => ours == null && theirs == null;

  /// The language to translate into, unless it is the book's own.
  String? get translateTo => switch (theirs) {
    MachinePlace(:final language) when language != this.language => language,
    _ => null,
  };

  String? get mismatch {
    final a = ourBook, b = theirBook;
    return a != null && b != null && a.isReady && b.isReady
        ? pairProblem(a, b)
        : null;
  }

  bool get isComplete {
    if (language == null) return false;
    if (theirs is MachinePlace) return translateTo != null;
    final b = theirBook;
    return b != null &&
        b.isReady &&
        primaryLanguage(b.language) != null &&
        mismatch == null;
  }

  /// The translation it has already: nothing to make again.
  bool get _unchanged {
    final k = _kept;
    if (k == null || k.docId != ourBook?.id) return false;
    return theirs is MachinePlace
        ? k.machine && k.language == translateTo
        : k.bookId != null && k.bookId == theirBook?.id;
  }

  /// What the computer downloads first; null for nothing.
  LearningAsset? get download {
    if (!isComplete || _unchanged) return null;
    final id = theirs is MachinePlace ? 'translator' : 'matcher';
    return _models.where((m) => m.id == id && !m.downloaded).firstOrNull;
  }

  /// No voice on the computer reads the book.
  bool get noVoice =>
      language != null &&
      speakable != null &&
      speakable!.isNotEmpty &&
      !speakable!.contains(language);

  /// Perhaps the very book, in a language the user reads.
  List<DocSummary> get guesses => ourBook != null && theirs == null
      ? editionGuesses(ourBook!, docs, reads)
      : const [];

  List<DocSummary> candidates(PairSide side) => side == PairSide.ours
      ? booksToLearn(docs, reads, speakable)
      : ourBook != null
      ? editionCandidates(ourBook!, docs, reads)
      : [
          for (final d in docs)
            if (d.isReady) d,
        ];

  // --- reading ---

  /// Reads what the form needs; again when the computer is back.
  Future<void> load() async {
    final api = _api;
    if (api == null || _loading) return;
    _loading = true;
    try {
      try {
        _models = await api.learningModels();
        tooOld = false;
      } on ApiException catch (e) {
        tooOld = e.notFound;
        if (tooOld) return;
        rethrow;
      }
      _readsSetting = ((await api.getSettings())['languages_read'] as List?)
          ?.whereType<String>()
          .toList();
      try {
        final models = await api.listModels();
        final engines = await api.listEngines();
        speakable = {
          for (final m in models)
            if (!m.isUnavailable)
              for (final l in m.languages) ?primaryLanguage(l),
          for (final e in engines)
            for (final v in e.voices) ?primaryLanguage(v.language),
        };
      } catch (_) {
        // Only to put the likely books first.
      }
      docs = await api.listDocs();
      loaded = true;
      await _settle();
    } catch (e) {
      app.noteTransportError(e);
    } finally {
      _loading = false;
      _changed();
    }
  }

  /// The books as they are now: how far the computer is reading them in.
  Future<void> _refresh() async {
    final api = _api;
    if (api == null) return;
    try {
      docs = await api.listDocs();
      await _settle();
      _changed();
    } catch (e) {
      app.noteTransportError(e);
    }
  }

  void _onApp() {
    if (app.isConnected && !loaded && !tooOld) unawaited(load());
    _changed();
  }

  void _onUploads() {
    var arrived = false;
    PairPlace? there(PairPlace? p) {
      if (p is! FilePlace) return p;
      final id = p.item?.docId;
      if (id == null) return p;
      arrived = true;
      // A book opened without adding it is deleted after a while.
      unawaited(_api?.keepBook(id).catchError((Object _) {}));
      return BookPlace(id);
    }

    ours = there(ours);
    theirs = there(theirs);
    if (arrived) unawaited(_refresh());
    _changed();
  }

  bool _isBusy(PairPlace? p) =>
      p is BookPlace && !isPlaceReady(p) && !isUnreadable(_doc(p));

  bool isPlaceReady(BookPlace p) => _doc(p)?.isReady ?? false;

  static bool isUnreadable(DocSummary? d) =>
      d != null && (d.status == 'failed' || d.status == 'error');

  void _changed() {
    if (_closed) return;
    if (loaded && (_isBusy(ours) || _isBusy(theirs))) {
      _poll ??= Timer(pollEvery, () async {
        await _refresh();
        _poll = null;
        _changed();
      });
    }
    notifyListeners();
  }

  /// Which is which, once every book has been read; then whether the one to
  /// learn from has a translation already.
  Future<void> _settle() async {
    final a = ourBook, b = theirBook;
    if (_unsorted &&
        (ours == null || (a?.isReady ?? false)) &&
        (theirs == null || (b?.isReady ?? false))) {
      _unsorted = false;
      if (a != null && isTurned(a, b, reads)) {
        _turn();
      }
    }
    final book = ourBook;
    if (book == null || !book.isReady || fixed || book.id == _keptFor) return;
    _keptFor = book.id;
    _kept = null;
    try {
      final r = await _api?.getReference(book.id);
      if (r == null || ourBook?.id != r.docId) return;
      if (r.bookId != null && !docs.any((d) => d.id == r.bookId)) return;
      _kept = r;
      theirs ??= r.bookId == null
          ? MachinePlace(r.language)
          : BookPlace(r.bookId!);
    } catch (_) {}
  }

  // --- choosing ---

  void put(PairSide side, PairPlace? place) {
    problem = null;
    // One taken away: what is left can still be the wrong way round.
    if (place != null) _unsorted = false;
    side == PairSide.ours ? ours = place : theirs = place;
    _changed();
    unawaited(_settle().then((_) => _changed()));
  }

  void useMachine() => put(
    PairSide.theirs,
    MachinePlace(reads.where((l) => l != language).firstOrNull),
  );

  void _turn() {
    final was = ours;
    ours = theirs;
    theirs = was;
  }

  void swap() {
    _turn();
    _unsorted = false;
    problem = null;
    _changed();
    unawaited(_settle().then((_) => _changed()));
  }

  /// Files chosen for one place, or ([side] null) for both.
  Future<void> take(List<BookFile> files, [PairSide? side]) async {
    if (files.isEmpty) return;
    problem = null;
    if (files.length > (fixed ? 1 : 2)) {
      problem = fixed
          ? 'Choose one book: the translation.'
          : 'Choose two files at most: the book, and the same book in another '
                'language.';
      return _changed();
    }
    final places = [
      for (final f in files) FilePlace(f.name ?? f.path.split('/').last),
    ];
    if (places.length == 2) {
      ours = places[0];
      theirs = places[1];
      _unsorted = true;
    } else {
      final alone = side == null && isEmpty;
      if (side == PairSide.theirs || fixed || (side == null && ours != null)) {
        theirs = places.single;
      } else {
        ours = places.single;
      }
      _unsorted = alone;
    }
    _changed();
    for (final (i, f) in files.indexed) {
      final added = await uploads.add(
        f.path,
        name: f.name,
        mime: f.mime,
        // The very book the computer has already is that book.
        opened: true,
      );
      places[i]
        ..item = added.item
        ..problem = added.problem;
      _onUploads(); // it can have arrived meanwhile
    }
  }

  Future<void> setLanguage(DocSummary d, String code) async {
    final api = _api;
    if (api == null) return;
    problem = null;
    try {
      final now = await api.updateDetails(d.id, {'language': code});
      docs = [for (final x in docs) x.id == d.id ? now : x];
    } catch (e) {
      app.noteTransportError(e);
      problem = "The language couldn't be changed. Try again.";
    }
    _changed();
  }

  /// Puts the book in Learning, with what was chosen beside it. False when
  /// it didn't work ([problem] says why).
  Future<bool> start({required bool translation}) async {
    final api = _api, book = ourBook;
    if (api == null || book == null || starting) return false;
    starting = true;
    problem = null;
    _changed();
    try {
      if (translation && !_unchanged) {
        final to = translateTo;
        final r = await api.setReference(
          book.id,
          bookId: to == null ? theirBook!.id : null,
          translateTo: to,
        );
        // The user just said what they read: words are explained in it.
        final reading = primaryLanguage(r?.language);
        if (reading != null && (_readsSetting ?? const []).isEmpty) {
          try {
            await api.putSettings({
              'languages_read': {reading, ...reads}.toList(),
            });
          } catch (_) {}
        }
      }
      if (!fixed && !book.learning) await api.setLearning(book.id, true);
      try {
        // As it is now, for the phone's Library and its offline copy.
        final now = await api.getDoc(book.id);
        docs = [for (final d in docs) d.id == now.id ? now : d];
      } catch (_) {}
      return true;
    } catch (e) {
      app.noteTransportError(e);
      problem = e is ApiException
          ? "Your computer couldn't add it. Try again."
          : "Couldn't reach your computer. Check that Kotoba is open.";
      return false;
    } finally {
      starting = false;
      _changed();
    }
  }

  @override
  void dispose() {
    _closed = true;
    _poll?.cancel();
    uploads.removeListener(_onUploads);
    app.removeListener(_onApp);
    super.dispose();
  }
}
