import 'dart:async';
import 'dart:math' as math;

import 'package:flutter/foundation.dart' show listEquals;
import 'package:flutter/gestures.dart';
import 'package:flutter/material.dart';
import 'package:flutter/rendering.dart'
    show RenderAbstractViewport, RenderParagraph, RenderSliverMultiBoxAdaptor;

import '../deps.dart';
import '../logic/prepare_estimate.dart' show isRightToLeft;
import '../protocol/book_text.dart' show BookImage;
import '../protocol/code_points.dart';
import '../protocol/friendly_error.dart';
import '../protocol/learning.dart';
import '../protocol/models.dart' show ApiException;
import '../protocol/text_models.dart';
import '../state/reading_settings.dart';
import '../theme/kotoba_theme.dart' show sentenceHighlight, wordHighlight;
import '../ui/ui.dart';
import 'book_image.dart';
import 'logic/read_along.dart';
import 'player_controller.dart';
import 'player_parts.dart';
import 'read_along_model.dart';
import 'word_sheet.dart';
import 'when_changed.dart';
import '../theme/tokens.dart';

/// The book text under the player: the sentence being read is highlighted
/// (and the word, when timings are known), the list follows playback until
/// the user scrolls away, and tapping a sentence seeks there.
class ReadAlongView extends StatefulWidget {
  const ReadAlongView({
    super.key,
    required this.controller,
    this.onScrolled,
    this.imageLoader,
    this.small = false,
  });
  final PlayerController controller;

  /// For the small floating window: text sized to the window, no pictures,
  /// and the spoken line (not just its paragraph) is kept in view.
  final bool small;

  /// Where the book's pictures come from; the app's (saved copy, then the
  /// desktop) by default. Without a loader or app, no pictures are shown.
  final BookImageLoader? imageLoader;

  /// Told whether the text is scrolled away from its top (the player shrinks
  /// its header then).
  final ValueChanged<bool>? onScrolled;

  @override
  State<ReadAlongView> createState() => _ReadAlongViewState();
}

class _ReadAlongViewState extends State<ReadAlongView> {
  // The small window starts where the voice is, never where the big
  // player's list was.
  late final _scroll = ScrollController(keepScrollOffset: !widget.small);

  /// Small window: the first entry its list holds. It starts at the spoken
  /// paragraph, so that is always laid out and nothing has to be searched
  /// for (a long way into a book, that search was seconds of wrong text:
  /// each step waited for the next word to bring a frame).
  int _base = -1;
  final _currentKey = GlobalKey();
  bool _follow = true;

  /// "Back to current" was put away: a small button in the corner is left,
  /// so a slip of the finger costs nothing. Until the next time the text is
  /// scrolled away from the voice.
  bool _backSmall = false;
  int _lastEntry = -1;
  int _lastSentence = -1;
  bool _scrollQueued = false;

  PlayerController get c => widget.controller;
  ReadAlongModel get m => c.readAlong!;

  late final _point = ChangedOnly(() => c, _pointKey);

  /// What the text shows of the playback position.
  Object? _pointKey() {
    final idx = m.index;
    if (idx == null) return null;
    final p = idx.locate(c.map, c.positionMs, words: _wordsAt(idx));
    return (
      identityHashCode(idx),
      identityHashCode(c.map),
      p?.entry,
      p?.sentence,
      p?.word,
      c.hasPlayed,
    );
  }

  @override
  void didUpdateWidget(ReadAlongView old) {
    super.didUpdateWidget(old);
    if (old.controller != widget.controller) {
      _point.rebind();
      old.controller.removeListener(_onPlayer);
      _picks = c.picks;
      c.addListener(_onPlayer);
    }
  }

  @override
  void initState() {
    super.initState();
    _picks = c.picks;
    c.addListener(_onPlayer);
    // Not while it is being built.
    WidgetsBinding.instance.addPostFrameCallback((_) {
      if (mounted) _onPlayer();
    });
  }

  int _picks = 0;

  void _onPlayer() {
    if (c.playing) c.learning?.begin();
    // Only reading, there is no "Back to current": the text goes to a place
    // that was picked by itself.
    if (c.picks != _picks) {
      _picks = c.picks;
      if (!_follow && !c.hasPlayed) _backToCurrent();
    }
  }

  /// A tap looks words up in this book, once it has been read aloud.
  bool _looksUp(ReadingSettings? look) =>
      !widget.small &&
      (look?.tapWords ?? true) &&
      (c.learning?.canLookUp ?? false);

  @override
  void dispose() {
    c.removeListener(_onPlayer);
    _point.dispose();
    _scroll.dispose();
    super.dispose();
  }

  /// What the text was last laid out with: [ReadingSettings.layoutKey] and
  /// the translation under it.
  Object? _layout;

  /// The next scroll goes there at once: the text was just laid out anew.
  bool _jump = false;

  /// The spoken word's line within entry [_lineEntry].
  Rect? _line;
  int _lineEntry = -1;

  void _onLine(int entry, int total, Rect line) {
    _line = line;
    _lineEntry = entry;
    if (widget.small) {
      _queueScroll(entry, total);
      return;
    }
    WidgetsBinding.instance.addPostFrameCallback((_) {
      if (mounted && _follow && !_scrollQueued && _lineHidden(entry)) {
        _scrollTo(entry, total, 0);
      }
    });
  }

  /// A paragraph too tall to be shown whole (large text, a short screen):
  /// following it means following the spoken line.
  bool _byLine(RenderObject ro, int entry) =>
      _line != null &&
      _lineEntry == entry &&
      (widget.small ||
          (ro as RenderBox).size.height >
              _scroll.position.viewportDimension * 0.6);

  /// The spoken line of a tall paragraph is out of view or in the fading
  /// edge of the text.
  bool _lineHidden(int entry) {
    final ro = _currentKey.currentContext?.findRenderObject();
    if (ro == null || !_scroll.hasClients || !_byLine(ro, entry)) return false;
    final pos = _scroll.position;
    final view = RenderAbstractViewport.of(ro);
    final top = view.getOffsetToReveal(ro, 0, rect: _line).offset;
    final bottom = view.getOffsetToReveal(ro, 1, rect: _line).offset;
    return pos.pixels > top - 20 && pos.pixels > pos.minScrollExtent ||
        pos.pixels < bottom + 20 && pos.pixels < pos.maxScrollExtent;
  }

  void _queueScroll(int entry, int total) {
    if (_scrollQueued) return;
    _scrollQueued = true;
    WidgetsBinding.instance
      ..addPostFrameCallback((_) {
        _scrollQueued = false;
        final jump = _jump;
        _jump = false;
        if (mounted && _follow) _scrollTo(entry, total, jump ? 1 : 0);
      })
      // Nothing else may be drawing (the small window): ask for the frame.
      ..scheduleFrame();
  }

  /// The first and last entry the list has laid out, and where they start.
  ({int first, double firstAt, int last, double lastAt})? _laidOut() {
    RenderSliverMultiBoxAdaptor? list;
    void visit(RenderObject o) {
      if (o is RenderSliverMultiBoxAdaptor) {
        list = o;
      } else if (list == null) {
        o.visitChildren(visit);
      }
    }

    final root = _scroll.position.context.notificationContext
        ?.findRenderObject();
    if (root != null) visit(root);
    final first = list?.firstChild, last = list?.lastChild;
    if (first == null || last == null) return null;
    return (
      first: list!.indexOf(first),
      firstAt: list!.childScrollOffset(first) ?? 0,
      last: list!.indexOf(last),
      lastAt: list!.childScrollOffset(last) ?? 0,
    );
  }

  void _scrollTo(int entry, int total, int attempt) {
    final ro = _currentKey.currentContext?.findRenderObject();
    if (ro != null && _scroll.hasClients) {
      // Only the text's own list scrolls (Scrollable.ensureVisible would
      // scroll every ancestor too: on a short landscape screen, the whole
      // player page, taking the controls off screen).
      final still = MediaQuery.disableAnimationsOf(context);
      final line = _line;
      if (line != null && _byLine(ro, entry)) {
        final pos = _scroll.position;
        final to = RenderAbstractViewport.of(ro)
            .getOffsetToReveal(ro, 0.35, rect: line)
            .offset
            .clamp(pos.minScrollExtent, pos.maxScrollExtent);
        if ((to - pos.pixels).abs() < 1) return;
        if (still || attempt > 0) {
          pos.jumpTo(to);
        } else {
          pos.animateTo(
            to,
            duration: const Duration(milliseconds: 300),
            curve: Curves.easeOut,
          );
        }
        return;
      }
      _scroll.position.ensureVisible(
        ro,
        alignment: 0.3,
        duration: attempt == 0 && !still
            ? const Duration(milliseconds: 300)
            : Duration.zero,
        curve: Curves.easeOut,
      );
      return;
    }
    // The item is not built (far away). Chunk heights vary, so a proportional
    // jump only lands near it: jump, look at which entries are laid out, and
    // correct by the average entry height until the target is among them.
    if (attempt >= 14 || !_scroll.hasClients || total < 2) return;
    final pos = _scroll.position;
    final avg = (pos.maxScrollExtent + pos.viewportDimension) / total;
    final laidOut = attempt == 0 ? null : _laidOut();
    final target = laidOut == null
        ? pos.maxScrollExtent * entry / (total - 1)
        : entry > laidOut.last
        ? laidOut.lastAt + (entry - laidOut.last) * avg
        : laidOut.firstAt - (laidOut.first - entry) * avg;
    _scroll.jumpTo(target.clamp(0.0, pos.maxScrollExtent));
    WidgetsBinding.instance
      ..addPostFrameCallback((_) {
        if (mounted && _follow) _scrollTo(entry, total, attempt + 1);
      })
      ..scheduleFrame();
  }

  /// Scrolled away from the voice. Someone who only reads has no voice to go
  /// back to: nothing until the book has been played since it was opened.
  bool get _away => !_follow && c.hasPlayed;

  void _backToCurrent() {
    setState(() => _follow = true);
    _lastEntry = -1; // forces a scroll on the next build
  }

  /// Counts taps: a word asked for before the last one is not opened when it
  /// comes in after all.
  int _taps = 0;

  Future<void> _tap(int entry, int sentence, int at) async {
    final tap = ++_taps;
    final prefs = Deps.maybeOf(context)?.reading;
    if (_looksUp(prefs?.reading)) {
      if (!c.learning!.began) return _readFrom(entry, sentence, aloud: true);
      if (await _lookUp(entry, sentence, at, tap) || !mounted) return;
      if (tap != _taps) return;
    }
    await _readFrom(entry, sentence);
  }

  /// Opens the word at [at] of the entry's text; false when there is none to
  /// look up (another language, no computer, between two words).
  Future<bool> _lookUp(int entry, int sentence, int at, int tap) async {
    final learning = c.learning, e = m.index?.entries[entry];
    final language = learning?.language(), api = learning?.api();
    final id = e?.sentenceId(sentence), chapter = e?.chunk.chapterId;
    final range = id == null ? null : m.book?.sentences[id];
    if (e == null || language == null || api == null) return false;
    if (chapter == null || range == null) return false;
    // Tokens count code points from the start of the whole sentence, which
    // can have begun in the entry before.
    final shift = range.start - e.chunk.charStart;
    final cp = e.codePoints;
    final WordToken? token;
    try {
      token = tokenAt(
        await learning!.wordsOf(chapter, id!),
        cp.point(at) - shift,
      );
    } on ApiException catch (e) {
      // An older computer has no words: the tap reads from there.
      if (e.status < 500) return false;
      if (mounted && tap == _taps) {
        showMessage(context, "Words can't be looked up right now");
      }
      return true;
    } catch (e) {
      // It took a while: jumping there now would come out of nowhere.
      if (mounted && tap == _taps) showMessage(context, requestErrorText(e));
      return true;
    }
    if (token == null || !mounted || tap != _taps) return false;
    final unspaced = language == 'zh' || language == 'ja';
    final match = learning.matchOf(id);
    final group = match?.sentences ?? [id];
    final nth = group.indexOf(id), between = unspaced ? '' : ' ';
    // A sentence can go on in the next entry.
    final whole = m.sentenceText(id) ?? '';
    final wcp = CodePoints(whole);
    final from = wcp.unit(token.start), to = wcp.unit(token.end);
    // Quiet while the word is open, also to hear it.
    final wasPlaying = c.playing;
    if (wasPlaying) unawaited(c.pause());
    final examples = [
      for (final other in learning.sentencesWith(chapter, token.lemma, id))
        if (m.sentenceText(other) case final said?)
          (said.trim(), learning.translationOf(other)),
    ]..sort((a, b) => a.$1.length.compareTo(b.$1.length)); // the short ones
    await showWordSheet(
      context,
      api: api,
      word: TappedWord(
        language: language,
        docId: c.download.docId,
        sentenceId: id,
        sentence: whole.trim(),
        surface: whole.substring(from, to),
        token: token,
        before: whole.substring(wcp.unit(token.start - 20), from),
        after: whole.substring(to, wcp.unit(token.end + 20)),
        translation: match?.text,
        translationLanguage: learning.reference?.language,
        machine: learning.reference?.isMachines(id) ?? false,
        translatedBefore: [
          for (final s in group.take(nth)) m.sentenceText(s) ?? '',
          whole.substring(0, from),
        ].join(between),
        translatedAfter: [
          whole.substring(to),
          for (final s in group.skip(nth + 1)) m.sentenceText(s) ?? '',
        ].join(between),
        examples: examples.take(2).toList(),
      ),
      // It says where words end, and their base forms.
      onDictionary: learning.forgetWords,
      onReadFromHere: () => unawaited(
        _readFrom(
          entry,
          sentence,
          // From the word itself: a sentence can be many lines long.
          at: math.max(0, cp.unit(token!.start + shift)),
          aloud: true,
        ),
      ),
    );
    if (wasPlaying && !c.playing) await c.play();
    return true;
  }

  /// [aloud]: also when it was paused.
  Future<void> _readFrom(
    int entry,
    int sentence, {
    int? at,
    bool aloud = false,
  }) async {
    final idx = m.index;
    if (idx == null) return;
    final id = idx.entries[entry].id;
    final words = m.wordsFor(id);
    final ms = idx.seekMs(c.map, entry, sentence, words: words, at: at);
    if (ms == null) return;
    setState(() => _follow = true);
    // From now on a tap is for a word.
    c.learning?.begin();
    // Phone or computer: neither, but here.
    if (c.choice != null) c.dismissChoice();
    await c.seekTo(ms);
    if (aloud && !c.playing) await c.play();
  }

  @override
  Widget build(BuildContext context) {
    if (c.readAlong == null) return const SizedBox.shrink();
    final reading = Deps.maybeOf(context)?.reading;
    return ListenableBuilder(
      // Position ticks (~10 a second) only rebuild the text when the spoken
      // chunk, sentence or word moved.
      listenable: Listenable.merge([_point, m, reading, c.learning]),
      builder: (context, _) {
        switch (m.status) {
          case TextStatus.loading:
            return const TextSkeleton();
          case TextStatus.unavailable:
            return _Unavailable(
              onRetry: () => m.load(c.map),
              connectedHint: c.isStream,
            );
          case TextStatus.ready:
            return _list(context, reading?.reading ?? const ReadingSettings());
        }
      },
    );
  }

  Widget _images(BuildContext context, List<BookImage> images) {
    final deps = Deps.maybeOf(context);
    if (widget.small) return const SizedBox.shrink();
    final loader =
        widget.imageLoader ?? (deps == null ? null : bookImageLoader(deps));
    if (loader == null || images.isEmpty) return const SizedBox.shrink();
    return Column(
      children: [
        for (final img in images)
          Padding(
            padding: const EdgeInsets.only(bottom: Space.s6),
            child: BookImageTile(
              key: ValueKey('img-${img.name}-${img.charStart}'),
              docId: c.download.docId,
              image: img,
              loader: loader,
            ),
          ),
      ],
    );
  }

  Widget _list(BuildContext context, ReadingSettings look) {
    final idx = m.index!;
    final cs = Theme.of(context).colorScheme;
    final cur = idx.locate(c.map, c.positionMs, words: _wordsAt(idx));
    if (cur != null) {
      final wi = wordWindow(cur.entry, idx.entries.length);
      m.prefetchWords([for (final i in wi) idx.entries[i].id]);
    }
    if (widget.small &&
        cur != null &&
        (_base < 0 ||
            cur.entry < _base ||
            cur.entry > _base + 40 ||
            (_lastEntry >= 0 && cur.entry > _lastEntry + 1))) {
      // First build, a jump, or far down the list: start it over here.
      _base = cur.entry;
      _lastEntry = -1;
      _line = null;
      _lineEntry = -1;
    }
    final first = widget.small ? math.max(0, _base) : 0;
    // A translation that comes in makes the paragraphs taller too.
    final layout = (
      look.layoutKey,
      look.translation && !widget.small ? c.learning?.reference : null,
      // The phone's own text size, or its screen shared with another app.
      widget.small ? null : MediaQuery.textScalerOf(context),
      widget.small ? null : MediaQuery.sizeOf(context).width,
    );
    if (_layout != layout) {
      if (_layout != null && _follow && cur != null) {
        // Every paragraph has another height: go back to the spoken text.
        _jump = true;
        _queueScroll(cur.entry - first, idx.entries.length - first);
      }
      _layout = layout;
    }
    if (_follow &&
        cur != null &&
        (cur.entry != _lastEntry || cur.sentence != _lastSentence)) {
      if (cur.entry != _lastEntry) {
        _queueScroll(cur.entry - first, idx.entries.length - first);
      }
      _lastEntry = cur.entry;
      _lastSentence = cur.sentence;
    }
    final bodyLarge =
        Theme.of(context).textTheme.bodyLarge ?? const TextStyle();
    final body = bodyLarge.copyWith(
      height: look.spacing.height,
      color: cs.onSurface,
      fontSize: (bodyLarge.fontSize ?? 16) * look.size / 100,
      // Android's own serif (Noto Serif), so nothing has to be shipped.
      fontFamily: look.font == ReadingFont.serif ? 'serif' : null,
    );
    final (wordColor, wordLine) = wordHighlight(cs, look.strength);
    // Small window: about 30 characters a line, so resizing it resizes the
    // text (the size and spacing set for the player don't apply).
    final base = widget.small
        ? body.copyWith(
            height: 1.45,
            fontSize: (MediaQuery.sizeOf(context).width / 16).clamp(10.0, 20.0),
          )
        : body;
    final side = widget.small ? 12.0 : 24.0;
    final direction = _directionOf(bookLanguage(Deps.maybeOf(context), c));
    return Column(
      children: [
        Expanded(
          child: Stack(
            fit: StackFit.expand,
            children: [
              NotificationListener<ScrollUpdateNotification>(
                onNotification: (n) {
                  // A finger moving the list (not our own scrolling, nor a tap
                  // while that is going on) stops following.
                  if (n.dragDetails != null && _follow) {
                    setState(() {
                      _follow = false;
                      _backSmall = false;
                    });
                  }
                  return false;
                },
                child: NotificationListener<ScrollNotification>(
                  onNotification: (n) {
                    if (n.depth == 0) {
                      widget.onScrolled?.call(n.metrics.pixels > 32);
                    }
                    return false;
                  },
                  // Text fades out under the header and above the controls
                  // instead of being clipped hard.
                  child: ShaderMask(
                    blendMode: BlendMode.dstIn,
                    shaderCallback: (r) => LinearGradient(
                      begin: Alignment.topCenter,
                      end: Alignment.bottomCenter,
                      colors: const [
                        Colors.transparent,
                        Colors.black,
                        Colors.black,
                        Colors.transparent,
                      ],
                      stops: [
                        0,
                        (28 / r.height).clamp(0.0, 0.3),
                        (1 - 20 / r.height).clamp(0.7, 1.0),
                        1,
                      ],
                    ).createShader(r),
                    child: LayoutBuilder(
                      builder: (context, box) => ListView.builder(
                        // A new list (scrolled to its top) each time the small
                        // window's list starts over.
                        key: widget.small
                            ? ValueKey('read-along-small-$first')
                            : const Key('read-along-list'),
                        controller: _scroll,
                        // Lines no wider than 680 (centred) on a tablet or in
                        // landscape; the whole width still scrolls.
                        padding: EdgeInsets.fromLTRB(
                          math.max(side, (box.maxWidth - 680) / Space.s1),
                          Space.s8,
                          math.max(side, (box.maxWidth - 680) / Space.s1),
                          Space.s11,
                        ),
                        itemCount:
                            idx.entries.length -
                            first +
                            (idx.trailingImages.isEmpty || widget.small
                                ? 0
                                : 1),
                        itemBuilder: (context, item) {
                          final i = first + item; // the entry
                          // Pictures after the last chunk of text.
                          if (i == idx.entries.length) {
                            return _images(context, idx.trailingImages);
                          }
                          final e = idx.entries[i];
                          final isCur = cur != null && cur.entry == i;
                          // The current-text key sits on the text alone, so
                          // following playback scrolls to the words, not to the
                          // pictures above them.
                          return Column(
                            key: ValueKey(e.id),
                            crossAxisAlignment: CrossAxisAlignment.stretch,
                            children: [
                              _images(context, e.imagesBefore),
                              KeyedSubtree(
                                key: isCur ? _currentKey : null,
                                child: Padding(
                                  padding: EdgeInsets.only(
                                    bottom: e.chunk.isHeading
                                        ? Space.s5
                                        : Space.s6,
                                  ),
                                  child: _ChunkText(
                                    text: e.chunk.text,
                                    sentences: e.sentences,
                                    styles: e.styles,
                                    currentSentence: isCur
                                        ? cur.sentence
                                        : null,
                                    currentWord: isCur ? cur.word : null,
                                    style: e.chunk.isHeading
                                        ? base.copyWith(
                                            fontWeight: FontWeight.w700,
                                            fontSize:
                                                (base.fontSize ?? 16) +
                                                (widget.small
                                                    ? 2
                                                    : 2 * look.size / 100),
                                          )
                                        : base,
                                    direction: direction,
                                    sentenceColor: look.highlightSentence
                                        ? sentenceHighlight(cs, look.strength)
                                        : null,
                                    wordColor: look.highlightWord
                                        ? wordColor
                                        : null,
                                    wordLine: wordLine,
                                    onTapSentence: (s, at) => _tap(i, s, at),
                                    onLine: isCur
                                        ? (r) => _onLine(
                                            item,
                                            idx.entries.length - first,
                                            r,
                                          )
                                        : null,
                                  ),
                                ),
                              ),
                              if (look.translation && !widget.small)
                                if (c.learning?.translationsFor(idx, e.id)
                                    case final parts? when parts.isNotEmpty)
                                  Padding(
                                    padding: const EdgeInsets.only(
                                      bottom: Space.s6,
                                    ),
                                    child: Text(
                                      parts.join(' '),
                                      textDirection: _directionOf(
                                        c.learning?.reference?.language,
                                      ),
                                      style: base.copyWith(
                                        color: cs.onSurfaceVariant,
                                        fontSize: (base.fontSize ?? 16) * 0.9,
                                      ),
                                    ),
                                  ),
                            ],
                          );
                        },
                      ),
                    ),
                  ),
                ),
              ),
              if (_away && _backSmall)
                PositionedDirectional(
                  end: Space.s3,
                  bottom: Space.s3,
                  child: IconButton.filledTonal(
                    key: const Key('back-to-current-small'),
                    tooltip: 'Back to current',
                    onPressed: _backToCurrent,
                    icon: const Icon(Icons.my_location_rounded),
                  ),
                ),
            ],
          ),
        ),
        if (_looksUp(look) && !c.learning!.began)
          Padding(
            key: const Key('start-hint'),
            padding: const EdgeInsets.fromLTRB(
              Space.s9,
              Space.s2,
              Space.s6,
              Space.s2,
            ),
            child: Row(
              children: [
                Expanded(
                  child: Text(
                    'Tap where you want to start listening',
                    style: Theme.of(context).textTheme.bodyMedium?.copyWith(
                      color: cs.onSurfaceVariant,
                    ),
                  ),
                ),
                TextButton(
                  key: const Key('look-up-instead'),
                  onPressed: c.learning!.begin,
                  child: const Text('Look up words instead'),
                ),
              ],
            ),
          ),
        // Its own row under the text (not floating over it), so the lines
        // it would cover stay readable.
        AnimatedSize(
          duration: MediaQuery.disableAnimationsOf(context)
              ? Duration.zero
              : const Duration(milliseconds: 200),
          curve: Curves.easeOutCubic,
          alignment: Alignment.topCenter,
          child: !_away || _backSmall
              ? const SizedBox(width: double.infinity)
              : Padding(
                  padding: const EdgeInsets.symmetric(vertical: Space.s3),
                  // Hide is at the other side from where the small button
                  // comes, so a double tap doesn't press that too.
                  child: Row(
                    children: [
                      const SizedBox(width: Space.s3),
                      TouchIconButton(
                        key: const Key('back-to-current-hide'),
                        tooltip: 'Make this button small',
                        icon: const Icon(Icons.close_rounded),
                        onPressed: () => setState(() => _backSmall = true),
                      ),
                      Expanded(
                        child: Center(
                          child: FilledButton.tonalIcon(
                            key: const Key('back-to-current'),
                            onPressed: _backToCurrent,
                            icon: const Icon(Icons.my_location_rounded),
                            label: const Text('Back to current'),
                          ),
                        ),
                      ),
                      const SizedBox(width: 48 + Space.s3), // centred
                    ],
                  ),
                ),
        ),
      ],
    );
  }

  List<ChunkWord>? _wordsAt(ReadAlongIndex idx) {
    final hit = c.map?.locate(c.positionMs);
    if (hit == null) return null;
    return m.wordsFor(hit.segment.chunkId);
  }
}

class _Unavailable extends StatelessWidget {
  const _Unavailable({required this.onRetry, required this.connectedHint});
  final VoidCallback onRetry;
  final bool connectedHint;

  @override
  Widget build(BuildContext context) {
    final cs = Theme.of(context).colorScheme;
    return Center(
      child: SingleChildScrollView(
        padding: const EdgeInsets.all(Space.s9),
        child: Column(
          mainAxisSize: MainAxisSize.min,
          children: [
            Icon(Icons.subject_rounded, color: cs.onSurfaceVariant, size: 36),
            const SizedBox(height: Space.s4),
            Text(
              connectedHint
                  ? "The text can't be loaded right now. Check that your computer is on and connected."
                  : "The text for this book isn't saved on your phone yet. "
                        "It will load the next time you're connected to your computer. "
                        'Playback is not affected.',
              key: const Key('text-unavailable'),
              textAlign: TextAlign.center,
              style: Theme.of(
                context,
              ).textTheme.bodyMedium?.copyWith(color: cs.onSurfaceVariant),
            ),
            const SizedBox(height: Space.s4),
            FilledButton.tonal(
              key: const Key('text-retry'),
              onPressed: onRetry,
              child: const Text('Try again'),
            ),
          ],
        ),
      ),
    );
  }
}

TextDirection _directionOf(String? language) =>
    isRightToLeft(language) ? TextDirection.rtl : TextDirection.ltr;

/// One chunk's text with the current sentence / word highlighted and a tap
/// target per sentence.
class _ChunkText extends StatefulWidget {
  const _ChunkText({
    required this.text,
    required this.sentences,
    required this.styles,
    required this.currentSentence,
    required this.currentWord,
    required this.style,
    required this.direction,
    required this.sentenceColor,
    required this.wordColor,
    required this.wordLine,
    required this.onTapSentence,
    this.onLine,
  });
  final String text;
  final List<SentenceSpan> sentences;
  final List<StyledSpan> styles;
  final int? currentSentence;
  final ({int start, int end})? currentWord;
  final TextStyle style;
  final TextDirection direction;
  final Color? sentenceColor, wordColor;
  final double wordLine;

  /// The sentence tapped, and where in the text.
  final void Function(int sentence, int offset) onTapSentence;

  /// Told the line being read (the word's, else the sentence's first) each
  /// time the highlight moved or was laid out again.
  final ValueChanged<Rect>? onLine;

  @override
  State<_ChunkText> createState() => _ChunkTextState();
}

class _ChunkTextState extends State<_ChunkText> {
  final _rec = <TapGestureRecognizer>[];

  /// The chunk's spans, made once per text/sentences/style (not per tick).
  TextSpan? _span;
  String? _spanText;
  List<SentenceSpan>? _spanSentences;
  List<StyledSpan>? _spanStyles;
  TextStyle? _spanStyle;

  TextSpan _spanFor(_ChunkText w) {
    final cached = _span;
    if (cached != null &&
        identical(_spanText, w.text) &&
        identical(_spanSentences, w.sentences) &&
        identical(_spanStyles, w.styles) &&
        _spanStyle == w.style) {
      return cached;
    }
    final spans = <InlineSpan>[];
    // [start, end) as one span, or cut where it turns italic or bold. Each
    // piece of a sentence has the sentence's tap.
    void add(int start, int end, [GestureRecognizer? tap]) {
      void piece(int a, int b, [TextStyle? style]) {
        if (a >= b) return;
        spans.add(
          TextSpan(text: w.text.substring(a, b), style: style, recognizer: tap),
        );
      }

      var from = start;
      for (final s in w.styles) {
        if (s.end <= from || s.start >= end) continue;
        final a = math.max(from, s.start), b = math.min(end, s.end);
        piece(from, a);
        piece(
          a,
          b,
          TextStyle(
            fontStyle: s.italic ? FontStyle.italic : null,
            fontWeight: s.bold ? FontWeight.w700 : null,
          ),
        );
        from = b;
      }
      piece(from, end);
    }

    var at = 0;
    for (var i = 0; i < w.sentences.length; i++) {
      final s = w.sentences[i];
      add(at, s.start);
      add(s.start, s.end, _recognizer(i));
      at = s.end;
    }
    add(at, w.text.length);
    _spanText = w.text;
    _spanSentences = w.sentences;
    _spanStyles = w.styles;
    _spanStyle = w.style;
    return _span = TextSpan(children: spans, style: w.style);
  }

  /// The highlight's rectangles, laid out again only when the sentence, the
  /// word, the width or the text size changed.
  Object? _rectsKey;
  (List<Rect>, List<Rect>) _rects = (const [], const []);

  final _textKey = GlobalKey();

  /// The character of the text under [at]; -1 beside the text.
  int _offsetAt(Offset at) {
    final box = _textKey.currentContext?.findRenderObject();
    if (box is! RenderParagraph) return -1;
    final p = box.globalToLocal(at);
    final near = box.getPositionForOffset(p).offset;
    // The nearest edge between two characters: the one tapped is before or
    // after it.
    for (final i in [near, near - 1]) {
      if (i < 0 || i >= widget.text.length) continue;
      final hit = box
          .getBoxesForSelection(
            TextSelection(baseOffset: i, extentOffset: i + 1),
          )
          .any((b) => b.toRect().inflate(1).contains(p));
      if (hit) return i;
    }
    return near;
  }

  TapGestureRecognizer _recognizer(int i) {
    while (_rec.length <= i) {
      final k = _rec.length;
      _rec.add(
        TapGestureRecognizer()
          ..onTapUp = (d) =>
              widget.onTapSentence(k, _offsetAt(d.globalPosition)),
      );
    }
    return _rec[i];
  }

  @override
  void dispose() {
    for (final r in _rec) {
      r.dispose();
    }
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final w = widget;
    final span = _spanFor(w);
    final cur = w.currentSentence;
    if (cur == null || cur >= w.sentences.length) {
      return Text.rich(span, key: _textKey, textDirection: w.direction);
    }
    // The highlight is painted behind the text as one rounded rectangle per
    // line (a background on the text itself is a ragged block). Plain
    // characters only, so selection offsets are the text's own offsets.
    final sentence = w.sentences[cur];
    final scaler = MediaQuery.textScalerOf(context);
    return LayoutBuilder(
      builder: (context, box) {
        final cw = w.currentWord;
        final key = (
          identityHashCode(span),
          cur,
          cw,
          box.maxWidth,
          scaler,
          w.direction,
        );
        if (key != _rectsKey) {
          final tp = TextPainter(
            text: span,
            textDirection: w.direction,
            textScaler: scaler,
            // As wide as the text below: its lines can start at the right.
          )..layout(minWidth: box.minWidth, maxWidth: box.maxWidth);
          List<Rect> rects(int start, int end) => lineRects([
            for (final b in tp.getBoxesForSelection(
              TextSelection(baseOffset: start, extentOffset: end),
            ))
              b.toRect(),
          ]);
          _rects = (
            rects(sentence.start, sentence.end),
            cw == null
                ? const <Rect>[]
                : rects(
                    cw.start.clamp(sentence.start, sentence.end),
                    cw.end.clamp(sentence.start, sentence.end),
                  ),
          );
          tp.dispose();
          _rectsKey = key;
          final line = _rects.$2.firstOrNull ?? _rects.$1.firstOrNull;
          if (line != null) w.onLine?.call(line);
        }
        final (sentenceRects, wordRects) = _rects;
        return CustomPaint(
          key: const Key('sentence-highlight'),
          painter: HighlightPainter(
            sentence: sentenceRects,
            word: wordRects,
            sentenceColor: w.sentenceColor,
            wordColor: w.wordColor,
            wordLine: w.wordLine,
          ),
          child: Text.rich(span, key: _textKey, textDirection: w.direction),
        );
      },
    );
  }
}

/// [boxes] with those on the same line joined into one: text that is partly
/// italic or bold comes in several, and the highlight is one shape a line.
List<Rect> lineRects(List<Rect> boxes) {
  final out = <Rect>[];
  for (final b in boxes) {
    final last = out.lastOrNull;
    if (last != null) {
      final shared =
          math.min(last.bottom, b.bottom) - math.max(last.top, b.top);
      if (shared > math.min(last.height, b.height) / 2) {
        out.last = last.expandToInclude(b);
        continue;
      }
    }
    out.add(b);
  }
  return out;
}

class HighlightPainter extends CustomPainter {
  HighlightPainter({
    required this.sentence,
    required this.word,
    required this.sentenceColor,
    required this.wordColor,
    this.wordLine = 1,
  });
  final List<Rect> sentence, word;

  /// Null: not highlighted.
  final Color? sentenceColor, wordColor;

  /// Thickness of the line under the word.
  final double wordLine;

  @override
  void paint(Canvas canvas, Size size) {
    if (sentenceColor case final color?) {
      // One shape: lines that touch (Japanese, tight spacing) would be darker
      // where they overlap.
      final all = Path();
      for (final r in sentence) {
        all.addRRect(
          RRect.fromRectAndRadius(
            r.inflate(3),
            const Radius.circular(Radii.sm),
          ),
        );
      }
      canvas.drawPath(all, Paint()..color = color);
    }
    // The current word: an underline (a shape cue, not only colour).
    if (wordColor case final color?) {
      final wp = Paint()..color = color;
      for (final r in word) {
        canvas.drawRect(
          Rect.fromLTRB(r.left, r.bottom - wordLine, r.right, r.bottom),
          wp,
        );
      }
    }
  }

  @override
  bool shouldRepaint(HighlightPainter o) =>
      !listEquals(o.sentence, sentence) ||
      !listEquals(o.word, word) ||
      o.sentenceColor != sentenceColor ||
      o.wordColor != wordColor ||
      o.wordLine != wordLine;
}
