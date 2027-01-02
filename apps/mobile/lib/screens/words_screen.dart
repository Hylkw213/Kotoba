import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'package:flutter/material.dart';

import '../deps.dart';
import '../player/audio_backend.dart';
import '../player/voice_sample_player.dart';
import '../player/word_sheet.dart' show spokenFile;
import '../protocol/friendly_error.dart';
import '../protocol/kotoba_api.dart';
import '../protocol/learning.dart';
import '../state/app_state.dart';
import '../storage/words_cache.dart';
import '../ui/ui.dart';
import '../theme/tokens.dart';

/// The words saved on the computer or the phone, with their sentences. The
/// list as last seen is kept, so it can be read offline; changing it needs
/// the computer.
class WordsScreen extends StatefulWidget {
  const WordsScreen({super.key, this.cacheFile, this.voiceBackend});

  /// Test seam; the app's own folder by default.
  final Future<File> Function()? cacheFile;

  /// Test seam; the phone's own player by default.
  final AudioBackend Function()? voiceBackend;

  @override
  State<WordsScreen> createState() => _WordsScreenState();
}

class _WordsScreenState extends State<WordsScreen> {
  late final _voice = VoiceSamplePlayer(backend: widget.voiceBackend)
    ..addListener(_onVoice);
  List<SavedWord>? _words;
  String? _error;
  AppState? _app;
  bool _online = false;

  Future<File> _cache() => (widget.cacheFile ?? savedWordsFile)();

  KotobaApi? get _api {
    final app = Deps.of(context).app;
    return app.isConnected ? app.api : null;
  }

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    if (_app != null) return;
    _app = Deps.of(context).app..addListener(_onApp);
    _online = _app!.isConnected;
    unawaited(_load());
  }

  /// The computer came in reach: its list, instead of the kept one.
  void _onApp() {
    final was = _online;
    _online = _app!.isConnected;
    if (_online && !was) unawaited(_load());
    if (_online != was) setState(() {});
  }

  String? _failed;
  void _onVoice() {
    final failed = _voice.failed;
    if (failed != null && failed != _failed && mounted) {
      showMessage(context, 'It could not be read out loud');
    }
    _failed = failed;
  }

  void _hear(SavedWord w) {
    final api = _api;
    if (api == null) {
      showMessage(context, 'Connect to your computer to hear it');
      return;
    }
    // Not on top of the book.
    final book = Deps.of(context).player?.current;
    if (book != null && book.playing) unawaited(book.pause());
    // The computer reads up to 2000 characters at once.
    final sentence = w.sentence?.trim() ?? '';
    final fits = sentence.isNotEmpty && sentence.runes.length <= 2000;
    unawaited(
      _voice.toggle(
        '${w.language}-${w.lemma}',
        () => spokenFile(
          api,
          w.language,
          fits ? sentence : w.lemma,
          docId: w.documentId,
        ),
      ),
    );
  }

  @override
  void dispose() {
    _app?.removeListener(_onApp);
    _voice.dispose();
    super.dispose();
  }

  Future<void> _load() async {
    final api = _api;
    if (_words == null) {
      try {
        final j = jsonDecode(await (await _cache()).readAsString()) as List;
        if (mounted) {
          setState(
            () => _words = [
              for (final w in j) SavedWord.fromJson(w as Map<String, dynamic>),
            ],
          );
        }
      } catch (_) {}
    }
    if (api == null) {
      if (mounted) setState(() => _words ??= const []);
      return;
    }
    try {
      final words = await api.savedWords();
      if (!mounted) return;
      setState(() {
        _words = words;
        _error = null;
      });
      try {
        await (await _cache()).writeAsString(
          jsonEncode([for (final w in words) w.toJson()]),
        );
      } catch (_) {
        // Only for reading it offline.
      }
    } catch (e) {
      if (mounted) {
        setState(() {
          _words ??= const [];
          _error = requestErrorText(e);
        });
      }
    }
  }

  Future<void> _put(SavedWord w, Map<String, Object?> body) async {
    final api = _api;
    if (api == null) {
      showMessage(context, 'Connect to your computer to change a word');
      return;
    }
    try {
      await api.putWord(w.language, w.lemma, body);
      await _load();
    } catch (e) {
      if (mounted) showMessage(context, requestErrorText(e));
    }
  }

  @override
  Widget build(BuildContext context) {
    final words = _words;
    final t = Theme.of(context);
    return Scaffold(
      appBar: AppBar(title: const Text('Saved words')),
      body: words == null
          ? const Loading()
          : RefreshIndicator(
              onRefresh: _load,
              child: ListView(
                key: const Key('words-list'),
                children: [
                  if (_error case final e?)
                    NoticeBanner(message: e, isError: true),
                  if (words.isEmpty)
                    Padding(
                      padding: const EdgeInsets.all(Space.s9),
                      child: Text(
                        _online
                            ? 'No saved words yet. Tap a word in a book you '
                                  'are learning from, then the bookmark.'
                            : 'Connect to your computer to see your saved '
                                  'words.',
                        style: t.textTheme.bodyLarge,
                      ),
                    ),
                  for (final w in words)
                    ListTile(
                      key: Key('word-${w.language}-${w.lemma}'),
                      title: Text(
                        [
                          w.lemma,
                          ?w.reading,
                          if (w.known) '· known',
                        ].join('  '),
                        style: t.textTheme.titleMedium,
                      ),
                      subtitle: Column(
                        crossAxisAlignment: CrossAxisAlignment.start,
                        children: [
                          if (w.definition case final d?) Text(d),
                          if (w.sentence case final s?)
                            Text(ownDirection(s), style: t.textTheme.bodyLarge),
                          if (w.reference case final r?) Text(ownDirection(r)),
                          if (w.note case final n? when n.isNotEmpty)
                            Text(ownDirection(n)),
                        ],
                      ),
                      isThreeLine: w.sentence != null,
                      onTap: () => _hear(w),
                      trailing: PopupMenuButton<String>(
                        key: Key('word-menu-${w.lemma}'),
                        onSelected: (v) => _put(
                          w,
                          v == 'remove'
                              ? {'saved': false}
                              : {'status': w.known ? 'learning' : 'known'},
                        ),
                        itemBuilder: (_) => [
                          PopupMenuItem(
                            value: 'known',
                            child: Text(
                              w.known
                                  ? 'Still learning it'
                                  : 'I know this word',
                            ),
                          ),
                          const PopupMenuItem(
                            value: 'remove',
                            child: Text('Remove from the list'),
                          ),
                        ],
                      ),
                    ),
                ],
              ),
            ),
    );
  }
}
