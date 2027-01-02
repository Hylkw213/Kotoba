import 'dart:async';
import 'dart:math' as math;

import 'package:flutter/material.dart';
import 'package:flutter/scheduler.dart';
import 'package:flutter/services.dart';

import '../deps.dart';
import '../connect/connect_ui.dart';
import '../platform.dart' show keepScreenOn;
import '../theme/tokens.dart';
import '../widgets/cover.dart';
import '../widgets/error_state.dart';
import '../theme/kotoba_theme.dart' show inactiveTrack, kotobaOverlayStyle;
import '../widgets/skeleton.dart';
import 'logic/stream_plan.dart' show StreamStatus;
import 'logic/timeline_map.dart';
import 'book_actions.dart';
import 'player_controller.dart';
import 'voice_sheet.dart';
import 'player_route.dart';
import 'player_host.dart';
import 'player_parts.dart' show bookLanguage;
import 'reading_sheet.dart';
import 'logic/skip.dart';
import 'logic/speed.dart';
import 'skip_icon.dart';
import 'turtle_button.dart';
import 'read_along_model.dart' show TextStatus;
import 'read_along_view.dart';
import 'small_window.dart';
import 'bookmark_button.dart';
import 'when_changed.dart';
import '../ui/ui.dart';

String speedLabel(double s) => speedMultiplierText(s);

/// What TalkBack says for the speed chip: "Playback speed, 1.25 times".
String speedSemantics(double s) {
  final n = s
      .toStringAsFixed(2)
      .replaceFirst(RegExp(r'0+$'), '')
      .replaceFirst(RegExp(r'\.$'), '');
  return 'Playback speed, $n times';
}

/// What TalkBack says for the sleep chip: "Sleep timer, 12 minutes left".
/// "≈ " before the times while the phone voice reads: they are worked out
/// from the text, so they differ from the prepared audio's for the same
/// place (and a switch of voice must not look like a jump).
String approxTime(PlayerController c) => c.phoneVoice.inUse ? '≈ ' : '';

String sleepSemantics({required bool active, Duration? remaining}) {
  if (remaining != null) {
    final m = (remaining.inSeconds / 60).ceil();
    return 'Sleep timer, $m minute${m == 1 ? '' : 's'} left';
  }
  return active ? 'Sleep timer, on' : 'Sleep timer, off';
}

class PlayerScreen extends StatefulWidget {
  /// How long the screen stays on without a touch while reading along.
  static const keepScreenOnFor = Duration(minutes: 15);

  const PlayerScreen({super.key, required this.controller, this.onRetry});
  final PlayerController controller;

  /// "Try again" after the book failed to open; by default closes the failed
  /// player and opens the book again ([retryPlayer]).
  final VoidCallback? onRetry;
  @override
  State<PlayerScreen> createState() => _PlayerScreenState();
}

class _PlayerScreenState extends State<PlayerScreen> {
  double? _drag;

  /// The text is scrolled away from its top: shrink the header to give it room.
  bool _compact = false;

  /// The read-along text is shown (when the book has any) instead of the cover.
  bool _showText = true;

  /// The folded controls (seek bar, chapters, sleep, bookmark) are unfolded
  /// while reading along.
  bool _moreControls = false;

  void _onTextScrolled(bool scrolled) {
    if (scrolled == _compact) return;
    WidgetsBinding.instance.addPostFrameCallback((_) {
      if (mounted && scrolled != _compact) setState(() => _compact = scrolled);
    });
  }

  PlayerController get c => widget.controller;

  /// Fires when anything but the position changed (the screen's frame,
  /// buttons, chapter, banners); the seek bar listens to [c] itself.
  late final _structure = ChangedOnly(() => c, () => _structureKey(c));

  int _shakeSeen = 0;

  void _onShakeExtended() {
    if (c.shakeExtensions == _shakeSeen) return;
    _shakeSeen = c.shakeExtensions;
    ScaffoldMessenger.maybeOf(context)?.showSnackBar(
      messageSnackBar(
        'Sleep timer extended',
        duration: const Duration(seconds: 2),
        topOf: context,
      ),
    );
  }

  @override
  void initState() {
    super.initState();
    _shakeSeen = c.shakeExtensions;
    c.addListener(_onShakeExtended);
    _watchClose(c);
  }

  @override
  void didUpdateWidget(PlayerScreen old) {
    super.didUpdateWidget(old);
    if (old.controller != widget.controller) {
      _structure.rebind();
      old.controller.removeListener(_onShakeExtended);
      _shakeSeen = c.shakeExtensions;
      c.addListener(_onShakeExtended);
      _watchClose(c);
    }
  }

  /// The book was closed under this screen (another one opened: from the
  /// computer, a bookmark, a second screen above): a screen under another
  /// goes; the top one shows nothing of it until it is closed or replaced
  /// (by whoever opened the other one, or by [_onHost]).
  /// Built with a closed player, it would listen to a disposed one.
  void _watchClose(PlayerController watched) {
    watched.whenClosed(() {
      if (!mounted || widget.controller != watched) return;
      final route = ModalRoute.of(context);
      if (route != null && route.isActive && !route.isCurrent) {
        Navigator.of(context).removeRoute(route);
      } else if (SchedulerBinding.instance.schedulerPhase ==
          SchedulerPhase.persistentCallbacks) {
        WidgetsBinding.instance.addPostFrameCallback((_) {
          if (mounted) setState(() {});
        });
      } else {
        setState(() {});
      }
    });
  }

  PlayerHost? _host;

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    final h = Deps.maybeOf(context)?.player;
    if (h == _host) return;
    _host?.removeListener(_onHost);
    _host = h?..addListener(_onHost);
  }

  /// The computer, or a headset button, opened another book while this page
  /// is in front: that book's page takes its place.
  void _onHost() {
    final next = _host?.takenOver;
    if (!mounted || !c.isClosed || next == null || next.isClosed) return;
    final route = ModalRoute.of(context);
    if (route == null || !route.isCurrent) return;
    Navigator.of(context).replace(oldRoute: route, newRoute: playerRoute(next));
  }

  @override
  void dispose() {
    _idleTimer?.cancel();
    _screenOn(false);
    smallWindow.detach(this);
    _structure.dispose();
    c.removeListener(_onShakeExtended);
    // A book only looked at (never played) while another one stays loaded
    // is let go with its screen.
    // Not now: notifying the host's listeners while the tree is being torn
    // down marks widgets dirty mid-frame (an assertion in debug builds).
    final h = _host?..removeListener(_onHost);
    if (h != null && h.preview == c) {
      final preview = c;
      scheduleMicrotask(() => unawaited(h.dropPreview(preview)));
    } else {
      final shown = c;
      scheduleMicrotask(
        () => h == null ? shown.onBackground() : h.pageClosed(shown),
      );
    }
    super.dispose();
  }

  /// Whether this screen asked for the screen to stay on.
  bool _keptOn = false;

  Timer? _idleTimer;

  /// No touch for [PlayerScreen.keepScreenOnFor]: the phone's own timeout again, until
  /// the next touch.
  bool _idle = false;

  /// Reading along while it plays, the screen stays on (the text moves on
  /// by itself, so nobody touches the phone), for up to [PlayerScreen.keepScreenOnFor]
  /// since the last touch (someone asleep with the book playing). Paused,
  /// the text hidden, or the player closed, it sleeps as the phone is set to.
  void _syncScreen() {
    final want = _hasText && c.playing && !_idle;
    if (want && _idleTimer == null) {
      _idleTimer = Timer(PlayerScreen.keepScreenOnFor, _wentIdle);
    }
    _screenOn(want);
    // Leaving the app now keeps the text in view in a small window.
    smallWindow.attach(this, c, auto: _hasText && c.playing);
  }

  void _wentIdle() {
    _idleTimer = null;
    if (!mounted) return;
    _idle = true;
    _screenOn(false);
  }

  /// A touch or scroll on the player: the [PlayerScreen.keepScreenOnFor] starts over.
  void _touched() {
    _idleTimer?.cancel();
    _idleTimer = null;
    _idle = false;
    _syncScreen();
  }

  void _screenOn(bool on) {
    if (on == _keptOn) return;
    _keptOn = on;
    unawaited(keepScreenOn(on));
  }

  void _retry() {
    final cb = widget.onRetry;
    if (cb != null) {
      cb();
    } else {
      retryPlayer(context, c);
    }
  }

  @override
  Widget build(BuildContext context) {
    if (c.isClosed) {
      _screenOn(false);
      smallWindow.detach(this);
      // Covered by another screen (the book that took its place): it goes.
      final route = ModalRoute.of(context);
      if (route != null && route.isActive && !route.isCurrent) {
        WidgetsBinding.instance.addPostFrameCallback((_) {
          if (mounted && route.isActive && !route.isCurrent) {
            Navigator.of(context).removeRoute(route);
          }
        });
      }
      return Scaffold(
        key: const Key('player-closed'),
        appBar: AppBar(
          leading: IconButton(
            tooltip: 'Close',
            icon: const Icon(Icons.keyboard_arrow_down_rounded),
            onPressed: () => Navigator.of(context).maybePop(),
          ),
        ),
      );
    }
    final cs = Theme.of(context).colorScheme;
    // Also rebuild when the app state changes (the connection, the settings).
    final app = Deps.maybeOf(context)?.app;
    final reading = Deps.maybeOf(context)?.reading;
    // The player's own messenger: its snackbars (some float at the top, see
    // [messageSnackBar] with `topOf`) show on this screen only, not also on the home
    // screen underneath, whose bottom bar is taller.
    // Any touch or scroll (passed on untouched) restarts the screen-on time.
    return Listener(
      onPointerDown: (_) => _touched(),
      onPointerSignal: (_) => _touched(),
      child: ScaffoldMessenger(
        child: ListenableBuilder(
          // Not every position tick: see [_structure].
          listenable: app == null
              ? _structure
              : Listenable.merge([_structure, app]),
          builder: (context, _) {
            _syncScreen();
            final dark = Theme.of(context).brightness == Brightness.dark;
            return AnnotatedRegion<SystemUiOverlayStyle>(
              value: kotobaOverlayStyle(
                dark ? Brightness.dark : Brightness.light,
              ),
              child: Scaffold(
                appBar: AppBar(
                  backgroundColor: Colors.transparent,
                  scrolledUnderElevation: 0,
                  centerTitle: true,
                  title: c.isStream
                      ? VoiceButton(controller: c, reopen: reopenPlayer)
                      : null,
                  leading: IconButton(
                    key: const Key('player-close'),
                    icon: const Icon(
                      Icons.keyboard_arrow_down_rounded,
                      size: 28,
                    ),
                    tooltip: 'Close',
                    onPressed: () => Navigator.of(context).maybePop(),
                  ),
                  actions: [
                    if (_hasText && reading != null)
                      IconButton(
                        key: const Key('reading-settings'),
                        tooltip: 'Reading settings',
                        icon: Text(
                          'Aa',
                          textScaler: TextScaler.noScaling,
                          style: TextStyle(
                            fontSize: 18,
                            fontWeight: FontWeight.w500,
                            color: cs.onSurfaceVariant,
                          ),
                        ),
                        onPressed: () => showReadingSheet(
                          context,
                          reading,
                          hasTranslation: c.learning?.reference != null,
                          machine: c.learning?.reference?.machine ?? false,
                          learning: c.learning?.language(),
                          canPace: c.listening != null,
                          noVoice: c.learning?.noVoice ?? false,
                        ),
                      ),
                    const DevicesButton(),
                    PopupMenuButton<Object>(
                      key: const Key('more'),
                      tooltip: 'More',
                      icon: const Icon(Icons.more_vert_rounded),
                      onSelected: (v) async {
                        if (v is BookAction) {
                          await runBookAction(context, c, v, show: showPlayer);
                        } else if (v == 'save') {
                          await showSaveSheet(
                            context,
                            c,
                            bookActionsFor(
                              context,
                              c,
                            ).where(isSaveAction).toList(),
                            show: showPlayer,
                          );
                        } else if (v == 'text') {
                          setState(() => _showText = !_showText);
                        } else if (v == 'stop') {
                          final host = Deps.maybeOf(context)?.player;
                          final nav = Navigator.of(context);
                          await host?.close();
                          if (nav.mounted) nav.maybePop();
                        }
                      },
                      itemBuilder: (context) {
                        final all = bookActionsFor(context, c);
                        final actions = [
                          for (final a in all)
                            if (!isSaveAction(a)) a,
                        ];
                        final saves = all.where(isSaveAction).toList();
                        // None can be done (no computer): say why, here.
                        final savesBlocked =
                            saves.isNotEmpty &&
                                saves.every(
                                  (a) => bookActionBlocked(context, a) != null,
                                )
                            ? bookActionBlocked(context, saves.first)
                            : null;
                        return [
                          if (c.readAlong != null) ...[
                            PopupMenuItem<Object>(
                              key: const Key('read-along-toggle'),
                              value: 'text',
                              child: Text(
                                _showText ? 'Hide text' : 'Show text',
                              ),
                            ),
                            const PopupMenuDivider(),
                          ],
                          for (final a in actions)
                            if (bookActionBlocked(context, a) == null)
                              PopupMenuItem<Object>(
                                key: Key('more-${a.name}'),
                                value: a,
                                child: Text(bookActionLabel(a)),
                              )
                            else
                              PopupMenuItem<Object>(
                                key: Key('more-${a.name}'),
                                value: a,
                                enabled: false,
                                child: Column(
                                  crossAxisAlignment: CrossAxisAlignment.start,
                                  mainAxisSize: MainAxisSize.min,
                                  children: [
                                    Text(bookActionLabel(a)),
                                    Text(
                                      bookActionBlocked(context, a)!,
                                      style: Theme.of(
                                        context,
                                      ).textTheme.bodySmall,
                                    ),
                                  ],
                                ),
                              ),
                          if (saves.isNotEmpty)
                            PopupMenuItem<Object>(
                              key: const Key('more-saveAudio'),
                              value: 'save',
                              enabled: savesBlocked == null,
                              child: savesBlocked == null
                                  ? const Text('Save as audio file…')
                                  : Column(
                                      crossAxisAlignment:
                                          CrossAxisAlignment.start,
                                      mainAxisSize: MainAxisSize.min,
                                      children: [
                                        const Text('Save as audio file…'),
                                        Text(
                                          savesBlocked,
                                          style: Theme.of(
                                            context,
                                          ).textTheme.bodySmall,
                                        ),
                                      ],
                                    ),
                            ),
                          if (actions.isNotEmpty || saves.isNotEmpty)
                            const PopupMenuDivider(),
                          const PopupMenuItem<Object>(
                            key: Key('more-stop'),
                            value: 'stop',
                            child: Text('Stop playback'),
                          ),
                        ];
                      },
                    ),
                    const SizedBox(width: Space.s2),
                  ],
                ),
                body: SafeArea(
                  top: false,
                  child: LayoutBuilder(
                    builder: (context, box) {
                      final controls = _controls(context, cs);
                      final banners = _banners(context);
                      // Short screens (landscape): one scrolling page.
                      if (box.maxHeight < 520) {
                        return ListView(
                          padding: const EdgeInsets.only(bottom: Space.s7),
                          children: [
                            ...banners,
                            _titleBlock(context, center: false, compact: false),
                            if (_hasText) SizedBox(height: 260, child: _text()),
                            ...controls,
                          ],
                        );
                      }
                      final bigCover = math.min(box.maxWidth - 48, 360.0);
                      return Column(
                        children: [
                          ...banners,
                          Expanded(
                            child: c.error != null
                                ? SingleChildScrollView(
                                    child: Column(
                                      children: [
                                        _titleBlock(
                                          context,
                                          center: true,
                                          compact: false,
                                        ),
                                        ErrorState(
                                          key: const Key('player-retry'),
                                          title: "Can't play this book",
                                          message: c.error!,
                                          details: c.errorDetails,
                                          onRetry: _retry,
                                        ),
                                      ],
                                    ),
                                  )
                                : _hasText
                                ? Column(
                                    children: [
                                      _titleBlock(
                                        context,
                                        center: false,
                                        compact: _compact,
                                      ),
                                      Expanded(child: _text()),
                                    ],
                                  )
                                // No text: cover and title sit in the middle
                                // of the space above the controls.
                                : LayoutBuilder(
                                    builder: (context, area) =>
                                        SingleChildScrollView(
                                          padding: const EdgeInsets.only(
                                            top: Space.s4,
                                          ),
                                          child: ConstrainedBox(
                                            constraints: BoxConstraints(
                                              minHeight: math.max(
                                                0,
                                                area.maxHeight - 8,
                                              ),
                                            ),
                                            child: Center(
                                              child: Column(
                                                mainAxisSize: MainAxisSize.min,
                                                children: [
                                                  _bigCover(
                                                    bigCover,
                                                    box.maxHeight * 0.42,
                                                  ),
                                                  const SizedBox(
                                                    height: Space.s8,
                                                  ),
                                                  _titleBlock(
                                                    context,
                                                    center: true,
                                                    compact: false,
                                                  ),
                                                ],
                                              ),
                                            ),
                                          ),
                                        ),
                                  ),
                          ),
                          Padding(
                            padding: const EdgeInsets.only(bottom: Space.s4),
                            child: Column(
                              mainAxisSize: MainAxisSize.min,
                              children: controls,
                            ),
                          ),
                        ],
                      );
                    },
                  ),
                ),
              ),
            );
          },
        ),
      ),
    );
  }

  bool get _hasText => c.readAlong != null && _showText;

  Widget _text() => ReadAlongView(controller: c, onScrolled: _onTextScrolled);

  Widget _bigCover(double width, double maxHeight) {
    final cs = Theme.of(context).colorScheme;
    final h = math.max(120.0, math.min(width * 1.5, maxHeight));
    return DecoratedBox(
      key: const Key('player-cover'),
      decoration: BoxDecoration(
        borderRadius: BorderRadius.circular(Radii.lg),
        boxShadow: [
          BoxShadow(
            color: cs.shadow.withValues(alpha: 0.28),
            blurRadius: 24,
            offset: const Offset(0, 8),
          ),
        ],
      ),
      child: CoverImage.id(
        c.download.docId,
        width: width,
        height: h,
        natural: true,
      ),
    );
  }

  /// Inline notices above the player: the phone-or-desktop position question
  /// and the streaming connection status.
  List<Widget> _banners(BuildContext context) {
    final status = c.streamStatus;
    final msg = c.streamMessage;
    final phone = c.phoneVoice;
    final deps = Deps.maybeOf(context);
    final voices = deps?.player?.phoneVoices;
    final language = bookLanguage(deps, c);
    return [
      if (c.choice != null)
        Padding(
          padding: const EdgeInsets.fromLTRB(Space.s7, 0, Space.s7, Space.s2),
          child: _ChoiceCard(c),
        ),
      if (c.isStream && deps != null) _NewVoiceBanner(c),
      if (phone.problem != null && c.error == null)
        NoticeBanner(
          key: const Key('phone-voice-problem'),
          message: phone.problem!.message(language),
          icon: Icons.record_voice_over_rounded,
          isError: true,
          actionLabel: voices == null ? null : 'Voices',
          onAction: () => unawaited(voices!.openSettings()),
        )
      else if (phone.preparedAgain)
        NoticeBanner(
          key: const Key('prepared-again'),
          message: 'The prepared audio is available again.',
          icon: Icons.graphic_eq_rounded,
          actionLabel: 'Switch back',
          onAction: () => unawaited(c.switchVoice(phone: false)),
        )
      else if (msg != null && c.error == null)
        NoticeBanner(
          key: const Key('stream-status'),
          message: msg,
          icon:
              status == StreamStatus.waiting || status == StreamStatus.needsCard
              ? Icons.hourglass_empty_rounded
              : status == StreamStatus.notSaved ||
                    status == StreamStatus.skippedUnsaved
              ? Icons.cloud_off_rounded
              : Icons.sync_problem_rounded,
          isError: status == StreamStatus.failed,
        ),
    ];
  }

  /// Book title (headline) and chapter; a skeleton for the chapter while the
  /// book opens. [compact]: small cover beside the text, for read-along.
  Widget _titleBlock(
    BuildContext context, {
    required bool center,
    required bool compact,
  }) {
    final cs = Theme.of(context).colorScheme;
    final tt = Theme.of(context).textTheme;
    final align = center ? CrossAxisAlignment.center : CrossAxisAlignment.start;
    final opening = c.loading && c.error == null;
    final chapter = c.chapterTitle ?? '';
    final texts = Column(
      crossAxisAlignment: align,
      mainAxisSize: MainAxisSize.min,
      children: [
        Text(
          ownDirection(c.download.docTitle),
          key: const Key('player-headline'),
          maxLines: center ? 3 : (compact ? 1 : 2),
          overflow: TextOverflow.ellipsis,
          textAlign: center ? TextAlign.center : TextAlign.start,
          style: center ? tt.headlineSmall : tt.titleMedium,
        ),
        // A file with only some of the book's chapters says which.
        if (c.download.chapters case final String some)
          Text(
            'Only ${some.toLowerCase()}',
            key: const Key('only-chapters'),
            maxLines: 1,
            overflow: TextOverflow.ellipsis,
            textAlign: center ? TextAlign.center : TextAlign.start,
            style: tt.labelMedium?.copyWith(color: cs.primary),
          ),
        const SizedBox(height: Space.s2),
        if (chapter.isNotEmpty)
          Text(
            ownDirection(chapter),
            key: const Key('chapter-title'),
            maxLines: 2,
            overflow: TextOverflow.ellipsis,
            textAlign: center ? TextAlign.center : TextAlign.start,
            style: tt.bodyMedium?.copyWith(color: cs.onSurfaceVariant),
          )
        else if (opening)
          const Skeleton(key: Key('chapter-skeleton'), width: 140, height: 16),
        if (!compact && c.leftOffLabel != null)
          Padding(
            padding: const EdgeInsets.only(top: Space.s2),
            child: Text(
              'You left off at ${c.leftOffLabel}',
              key: const Key('left-off-line'),
              textAlign: center ? TextAlign.center : TextAlign.start,
              style: tt.bodySmall?.copyWith(color: cs.onSurfaceVariant),
            ),
          ),
      ],
    );
    if (center) {
      return Padding(
        padding: const EdgeInsets.symmetric(horizontal: Space.s9),
        child: SizedBox(width: double.infinity, child: texts),
      );
    }
    return AnimatedSize(
      duration: MediaQuery.disableAnimationsOf(context)
          ? Duration.zero
          : const Duration(milliseconds: 200),
      curve: Curves.easeOutCubic,
      alignment: Alignment.topLeft,
      child: Padding(
        padding: const EdgeInsets.fromLTRB(
          Space.s9,
          Space.s2,
          Space.s9,
          Space.s4,
        ),
        child: Row(
          crossAxisAlignment: CrossAxisAlignment.center,
          children: [
            CoverImage.id(
              c.download.docId,
              width: compact ? 32 : 48,
              height: compact ? 44 : 64,
              natural: true,
            ),
            const SizedBox(width: Space.s6),
            Expanded(child: texts),
          ],
        ),
      ),
    );
  }

  /// What the seek bar, the progress line and the times show: they follow
  /// the place, but are only drawn again when they look different.
  Object _placeKey() {
    final dur = c.durationMs, pos = math.min(c.positionMs, dur);
    return (
      dur,
      dur > 0 ? pos * 1000 ~/ dur : 0,
      pos ~/ 1000,
      (dur - pos) ~/ 1000,
      c.loading,
      c.error,
      c.leftOffMs,
      c.phoneVoice.inUse,
      c.sleep.active,
      c.sleepRemaining?.inSeconds,
    );
  }

  /// The seek bar and the times under it: the only part of the player that
  /// follows the ~10 Hz position ticks (the rest rebuilds on real changes).
  Widget _seekAndTimes(BuildContext context, ColorScheme cs) {
    final dur = c.durationMs;
    final pos = (_drag ?? c.positionMs.toDouble()).clamp(
      0.0,
      dur > 0 ? dur.toDouble() : 1.0,
    );
    final tt = Theme.of(context).textTheme;
    final timeStyle = tt.labelSmall?.copyWith(
      color: cs.onSurfaceVariant,
      fontFeatures: const [FontFeature.tabularFigures()],
    );
    final waiting = c.loading && c.error == null && dur == 0;
    final seekTheme = SliderTheme.of(context).copyWith(
      trackHeight: 3,
      activeTrackColor: cs.primary,
      inactiveTrackColor: inactiveTrack(cs),
      thumbColor: cs.primary,
      overlayColor: cs.primary.withValues(alpha: 0.12),
      trackShape: const RoundedRectSliderTrackShape(),
      thumbShape: RoundSliderThumbShape(
        enabledThumbRadius: _drag == null ? 4 : 8,
        elevation: 0,
        pressedElevation: 0,
      ),
      // A 48dp touch target around the thin track.
      overlayShape: const RoundSliderOverlayShape(overlayRadius: 24),
    );
    Widget seek;
    if (waiting) {
      seek = const Padding(
        key: Key('seek-skeleton'),
        padding: EdgeInsets.symmetric(horizontal: Space.s9, vertical: Space.s9),
        child: Skeleton(height: 3, radius: 2),
      );
    } else {
      seek = Stack(
        alignment: Alignment.center,
        children: [
          SliderTheme(
            data: seekTheme,
            child: Slider(
              key: const Key('seek'),
              value: pos,
              max: dur > 0 ? dur.toDouble() : 1.0,
              semanticFormatterCallback: (v) =>
                  '${formatHms(v.round())} of ${formatHms(dur)}',
              onChanged: dur > 0 ? (v) => setState(() => _drag = v) : null,
              onChangeEnd: (v) async {
                await c.seekTo(v.round());
                if (mounted) setState(() => _drag = null);
              },
            ),
          ),
          if (c.leftOffMs != null && dur > 0)
            Positioned.fill(
              child: IgnorePointer(
                child: LayoutBuilder(
                  builder: (context, box) {
                    const inset = 24.0; // the slider's overlay radius
                    final x =
                        inset +
                        (c.leftOffMs! / dur).clamp(0.0, 1.0) *
                            (box.maxWidth - 2 * inset);
                    final thumb =
                        inset + pos / dur * (box.maxWidth - 2 * inset);
                    // Not drawn while the thumb sits on it (they would
                    // read as one smudge), but still announced.
                    final covered = (x - thumb).abs() < 10;
                    return Stack(
                      children: [
                        Positioned(
                          left: x - 1,
                          top: box.maxHeight / 2 - 7,
                          child: Semantics(
                            label: 'Left-off point, ${c.leftOffLabel}',
                            child: Container(
                              key: const Key('left-off-marker'),
                              width: 2,
                              height: 14,
                              decoration: BoxDecoration(
                                color: covered
                                    ? Colors.transparent
                                    : cs.onSurfaceVariant,
                                borderRadius: BorderRadius.circular(Radii.xs),
                              ),
                            ),
                          ),
                        ),
                      ],
                    );
                  },
                ),
              ),
            ),
        ],
      );
    }
    return Column(
      mainAxisSize: MainAxisSize.min,
      children: [
        Padding(
          padding: const EdgeInsets.symmetric(horizontal: Space.s4),
          child: seek,
        ),
        Padding(
          // Under the ends of the track: 8 outer padding + the slider's
          // 24px overlay inset.
          padding: const EdgeInsets.symmetric(horizontal: Space.s10),
          child: waiting
              ? const Row(
                  mainAxisAlignment: MainAxisAlignment.spaceBetween,
                  children: [
                    Skeleton(width: 32, height: 10),
                    Skeleton(width: 32, height: 10),
                  ],
                )
              : Row(
                  mainAxisAlignment: MainAxisAlignment.spaceBetween,
                  children: [
                    Text(
                      '${approxTime(c)}${formatHms(pos.round())}',
                      key: const Key('elapsed'),
                      style: timeStyle,
                    ),
                    Text(
                      '${approxTime(c)}-${formatHms(dur - pos.round())}',
                      key: const Key('remaining'),
                      style: timeStyle,
                    ),
                  ],
                ),
        ),
      ],
    );
  }

  /// With the text on screen the controls fold to one row: speed, skip
  /// back, play, skip forward and an arrow for the rest (seek bar, chapters,
  /// sleep, bookmark). Without text everything is always there.
  List<Widget> _controls(BuildContext context, ColorScheme cs) {
    final text = c.readAlong;
    return [
      ListenableBuilder(
        // (Inside a builder on [_structure] itself.)
        listenable: text ?? _structure,
        builder: (context, _) {
          final reading =
              _hasText &&
              c.error == null &&
              text?.status != TextStatus.unavailable;
          return AnimatedSize(
            duration: MediaQuery.disableAnimationsOf(context)
                ? Duration.zero
                : const Duration(milliseconds: 200),
            curve: Curves.easeOutCubic,
            alignment: Alignment.topCenter,
            child: Column(
              mainAxisSize: MainAxisSize.min,
              children: reading && !_moreControls
                  ? _readingControls(context, cs)
                  : _allControls(context, cs, foldable: reading),
            ),
          );
        },
      ),
    ];
  }

  List<Widget> _readingControls(BuildContext context, ColorScheme cs) {
    return [
      WhenChanged(
        listenable: c,
        keyOf: _placeKey,
        builder: (context) => _progressLine(context, cs),
      ),
      const SizedBox(height: Space.s2),
      Padding(
        padding: const EdgeInsets.symmetric(horizontal: Space.s7),
        child: Row(
          children: [
            Expanded(child: _speedAction(context)),
            if (_turtle() case final turtle?)
              Expanded(child: Center(child: turtle)),
            Expanded(child: Center(child: _skipBackButton())),
            Padding(
              padding: const EdgeInsets.symmetric(horizontal: Space.s2),
              child: _playButton(cs),
            ),
            Expanded(child: Center(child: _skipForwardButton())),
            Expanded(child: Center(child: _foldButton(cs, more: true))),
          ],
        ),
      ),
    ];
  }

  /// Where the book is, to look at only: the seek bar is in the full set.
  Widget _progressLine(BuildContext context, ColorScheme cs) {
    final dur = c.durationMs;
    final pos = math.min(c.positionMs, dur);
    final style = Theme.of(context).textTheme.labelSmall?.copyWith(
      color: cs.onSurfaceVariant,
      fontFeatures: const [FontFeature.tabularFigures()],
    );
    final waiting = c.loading && c.error == null && dur == 0;
    return Padding(
      padding: const EdgeInsets.fromLTRB(
        Space.s9,
        Space.s4,
        Space.s9,
        Space.s2,
      ),
      child: waiting
          ? const Skeleton(key: Key('seek-skeleton'), height: 3, radius: 2)
          : Row(
              children: [
                Text(formatHms(pos), key: const Key('elapsed'), style: style),
                const SizedBox(width: Space.s6),
                Expanded(
                  child: ProgressLine(
                    key: const Key('reading-progress'),
                    value: dur > 0 ? pos / dur : 0,
                  ),
                ),
                const SizedBox(width: Space.s6),
                Text(
                  '${approxTime(c)}-${formatHms(dur - pos)}',
                  key: const Key('remaining'),
                  style: style,
                ),
                // Sleep is folded away: a running timer still shows.
                if (c.sleep.active) ...[
                  const SizedBox(width: Space.s6),
                  Icon(
                    Icons.bedtime_rounded,
                    key: const Key('sleep-running'),
                    size: 14,
                    color: cs.onSurface,
                    semanticLabel: sleepSemantics(
                      active: true,
                      remaining: c.sleepRemaining,
                    ),
                  ),
                  if (c.sleepRemaining != null) ...[
                    const SizedBox(width: Space.s2),
                    ExcludeSemantics(
                      child: Text(
                        formatHms(c.sleepRemaining!.inMilliseconds),
                        style: style?.copyWith(color: cs.onSurface),
                      ),
                    ),
                  ],
                ],
              ],
            ),
    );
  }

  /// Only in a book in a language being learned.
  Widget? _turtle() {
    final l = c.listening;
    return l == null || c.learning?.language() == null
        ? null
        : TurtleButton(listening: l);
  }

  Widget _skipBackButton() => TouchIconButton(
    key: const Key('skip-back'),
    tooltip: 'Back $skipSeconds seconds',
    iconSize: 28,
    size: 44,
    icon: const SkipIcon(forward: false),
    onPressed: c.rewind,
  );

  Widget _skipForwardButton() => TouchIconButton(
    key: const Key('skip-fwd'),
    tooltip: 'Forward $skipSeconds seconds',
    iconSize: 28,
    size: 44,
    icon: const SkipIcon(forward: true),
    onPressed: c.forward,
  );

  /// Unfolds ([more]) or folds the rest of the controls (chapters, sleep,
  /// bookmark): labelled like Speed beside it, since an arrow alone did not
  /// say that Chapters and Sleep are behind it.
  Widget _foldButton(ColorScheme cs, {required bool more}) => IconLabelButton(
    key: Key(more ? 'more-controls' : 'fewer-controls'),
    icon: Icon(
      more
          ? Icons.keyboard_arrow_up_rounded
          : Icons.keyboard_arrow_down_rounded,
    ),
    label: more ? 'More' : 'Less',
    semanticsLabel: more
        ? 'More controls: chapters, sleep timer, bookmark'
        : 'Fewer controls',
    onPressed: () => setState(() => _moreControls = more),
  );

  Widget _playButton(ColorScheme cs) {
    final busy = c.loading && c.error == null;
    return PlayButton(
      key: const Key('play-pause'),
      playing: c.playing,
      busy: busy,
      large: true,
      // A streamed book can be paused while it waits.
      onPressed: c.error != null || (c.loading && !c.isStream)
          ? null
          : () => unawaited(c.playing ? c.pause() : c.playOrAsk()),
    );
  }

  Widget _speedAction(BuildContext context) => IconLabelButton(
    key: const Key('speed'),
    icon: const Icon(Icons.speed_rounded),
    label: speedLabel(c.speed),
    semanticsLabel: speedSemantics(c.speed),
    active: c.speed != 1.0,
    onPressed: () => _speedSheet(context),
  );

  Widget _sleepAction(BuildContext context) => IconLabelButton(
    key: const Key('sleep'),
    icon: Icon(c.sleep.active ? Icons.bedtime_rounded : Icons.bedtime_outlined),
    label: c.sleepRemaining == null
        ? 'Sleep'
        : formatHms(c.sleepRemaining!.inMilliseconds),
    semanticsLabel: sleepSemantics(
      active: c.sleep.active,
      remaining: c.sleepRemaining,
    ),
    active: c.sleep.active,
    onPressed: () => _sleepSheet(context),
  );

  List<Widget> _allControls(
    BuildContext context,
    ColorScheme cs, {
    required bool foldable,
  }) {
    const gap = SizedBox(width: Space.s2);
    final turtle = _turtle();
    return [
      WhenChanged(
        listenable: c,
        keyOf: _placeKey,
        builder: (context) => _seekAndTimes(context, cs),
      ),
      const SizedBox(height: Space.s1),
      // The turtle makes it wider than a small phone.
      FittedBox(
        fit: BoxFit.scaleDown,
        child: Row(
          mainAxisAlignment: MainAxisAlignment.center,
          children: [
            ?turtle,
            _skipBackButton(),
            gap,
            _playButton(cs),
            gap,
            _skipForwardButton(),
            if (turtle != null) const SizedBox(width: 48), // Play in the middle
          ],
        ),
      ),
      const SizedBox(height: Space.s2),
      // Always on screen, one line: what is set (speed, a running timer)
      // stays readable without opening anything.
      Padding(
        padding: const EdgeInsets.symmetric(horizontal: Space.s7),
        child: Row(
          children: [
            Expanded(child: _speedAction(context)),
            if (c.hasChapters)
              Expanded(
                child: IconLabelButton(
                  key: const Key('chapters'),
                  icon: const Icon(Icons.list_rounded),
                  label: 'Chapters',
                  onPressed: () => _chapterSheet(context),
                ),
              ),
            Expanded(child: _sleepAction(context)),
            if (Deps.maybeOf(context)?.player?.bookmarks != null)
              Expanded(child: BookmarkButton(controller: c)),
            if (foldable) _foldButton(cs, more: false),
          ],
        ),
      ),
    ];
  }

  void _speedSheet(BuildContext context) {
    showSheet<void>(
      context,
      isScrollControlled: false,
      builder: (ctx) => SingleChildScrollView(
        padding: const EdgeInsets.all(Space.s7),
        child: ListenableBuilder(
          listenable: c,
          builder: (ctx, _) => Column(
            mainAxisSize: MainAxisSize.min,
            children: [
              Text(
                speedLabel(c.speed),
                key: const Key('speed-value'),
                style: Theme.of(ctx).textTheme.headlineSmall,
              ),
              Row(
                children: [
                  IconButton.outlined(
                    key: const Key('speed-down'),
                    tooltip: 'Slower',
                    icon: const Icon(Icons.remove_rounded),
                    onPressed: c.speed <= speedMin + 1e-6
                        ? null
                        : () => c.setSpeed(snapSpeed(c.speed - speedStep)),
                  ),
                  Expanded(
                    child: Slider(
                      key: const Key('speed-slider'),
                      min: speedMin,
                      max: speedMax,
                      divisions: speedDivisions,
                      value: snapSpeed(c.speed),
                      label: speedLabel(c.speed),
                      semanticFormatterCallback: (v) =>
                          speedLabel(snapSpeed(v)),
                      onChanged: (v) => c.setSpeed(snapSpeed(v)),
                    ),
                  ),
                  IconButton.outlined(
                    key: const Key('speed-up'),
                    tooltip: 'Faster',
                    icon: const Icon(Icons.add_rounded),
                    onPressed: c.speed >= speedMax - 1e-6
                        ? null
                        : () => c.setSpeed(snapSpeed(c.speed + speedStep)),
                  ),
                ],
              ),
              const SizedBox(height: Space.s4),
              Wrap(
                spacing: Space.s4,
                runSpacing: Space.s4,
                children: [
                  for (final s in speedPresets)
                    ChoiceChip(
                      key: Key('speed-$s'),
                      label: Text(speedLabel(s)),
                      selected: (c.speed - s).abs() < 1e-6,
                      onSelected: (_) {
                        c.setSpeed(s);
                        Navigator.pop(ctx);
                      },
                    ),
                ],
              ),
            ],
          ),
        ),
      ),
    );
  }

  void _chapterSheet(BuildContext context) {
    final cur = c.chapterIndex;
    showSheet<void>(
      context,
      safeArea: false,
      builder: (ctx) => DraggableScrollableSheet(
        expand: false,
        initialChildSize: 0.7,
        builder: (ctx, scroll) => Column(
          children: [
            _sheetTitle(ctx, 'Chapters'),
            Expanded(
              child: _ScrollToCurrent(
                controller: scroll,
                index: cur,
                extent: chapterRowExtent(ctx),
                child: ListView.builder(
                  controller: scroll,
                  // The last chapter clear of the system navigation bar.
                  padding: EdgeInsets.only(
                    bottom: MediaQuery.paddingOf(ctx).bottom + Space.s4,
                  ),
                  itemExtent: chapterRowExtent(ctx),
                  itemCount: c.chapters.length,
                  itemBuilder: (ctx, i) {
                    final ch = c.chapters[i];
                    final selected = i == cur;
                    return ListTile(
                      key: Key('chapter-$i'),
                      selected: selected,
                      selectedTileColor: Theme.of(
                        ctx,
                      ).colorScheme.secondaryContainer,
                      leading: selected
                          ? const Icon(Icons.graphic_eq_rounded)
                          : null,
                      title: Text(
                        ownDirection(ch.title),
                        maxLines: 2,
                        overflow: TextOverflow.ellipsis,
                      ),
                      trailing: Text(formatHms(ch.startMs)),
                      onTap: () {
                        c.jumpToChapter(i);
                        Navigator.pop(ctx);
                      },
                    );
                  },
                ),
              ),
            ),
          ],
        ),
      ),
    );
  }

  /// A sheet's title, as the voice and save sheets have one.
  static Widget _sheetTitle(BuildContext context, String text) => Padding(
    padding: const EdgeInsets.fromLTRB(Space.s9, Space.s7, Space.s9, Space.s4),
    child: Align(
      alignment: Alignment.centerLeft,
      child: Text(text, style: Theme.of(context).textTheme.titleLarge),
    ),
  );

  void _sleepSheet(BuildContext context) {
    final left = c.sleepRemaining;
    showSheet<void>(
      context,
      safeArea: false,
      builder: (ctx) => SafeArea(
        // Eight presets plus cancel outgrow a small screen: scroll.
        child: SingleChildScrollView(
          child: Column(
            mainAxisSize: MainAxisSize.min,
            crossAxisAlignment: CrossAxisAlignment.stretch,
            children: [
              _sheetTitle(ctx, 'Sleep timer'),
              // What runs now, before the choices that replace it.
              if (c.sleep.active)
                Padding(
                  key: const Key('sleep-running'),
                  padding: const EdgeInsets.fromLTRB(
                    Space.s9,
                    0,
                    Space.s9,
                    Space.s4,
                  ),
                  child: Text(
                    left == null
                        ? 'Stops at the end of this chapter'
                        : 'Stops in ${formatHms(left.inMilliseconds)}',
                    style: Theme.of(ctx).textTheme.bodyMedium?.copyWith(
                      color: Theme.of(ctx).colorScheme.onSurfaceVariant,
                    ),
                  ),
                ),
              for (final m in const [5, 10, 15, 30, 45, 60, 90])
                ListTile(
                  key: Key('sleep-$m'),
                  title: Text('$m minutes'),
                  onTap: () {
                    c.setSleepAfter(Duration(minutes: m));
                    Navigator.pop(ctx);
                  },
                ),
              if (c.hasChapters)
                ListTile(
                  key: const Key('sleep-eoc'),
                  title: const Text('End of chapter'),
                  onTap: () {
                    c.setSleepEndOfChapter();
                    Navigator.pop(ctx);
                  },
                ),
              if (c.sleep.active)
                ListTile(
                  key: const Key('sleep-cancel'),
                  leading: const Icon(Icons.close_rounded),
                  title: const Text('Cancel timer'),
                  onTap: () {
                    c.cancelSleep();
                    Navigator.pop(ctx);
                  },
                ),
            ],
          ),
        ),
      ),
    );
  }
}

/// "Your phone and computer stopped at different places": one button per
/// device, the newer one marked, the one the book opened at highlighted.
class _ChoiceCard extends StatelessWidget {
  const _ChoiceCard(this.c);
  final PlayerController c;

  @override
  Widget build(BuildContext context) {
    final o = c.choice!;
    final cs = Theme.of(context).colorScheme;
    final tt = Theme.of(context).textTheme;
    String where(String? ch, int ms) =>
        [if (ch != null && ch.isNotEmpty) ch, formatHms(ms)].join(' · ');

    Widget option({
      required bool desktop,
      required String device,
      required String place,
      required bool newer,
    }) {
      final current = desktop == o.atDesktop;
      final label = Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        mainAxisSize: MainAxisSize.min,
        children: [
          Row(
            children: [
              Text(device, style: const TextStyle(fontWeight: FontWeight.w600)),
              if (newer)
                Container(
                  key: Key(
                    desktop ? 'choice-newer-desktop' : 'choice-newer-phone',
                  ),
                  margin: const EdgeInsets.only(left: Space.s4),
                  padding: const EdgeInsets.symmetric(horizontal: Space.s3),
                  decoration: BoxDecoration(
                    color: cs.tertiary,
                    borderRadius: BorderRadius.circular(Radii.lg),
                  ),
                  child: Text(
                    'newer',
                    style: TextStyle(fontSize: 12, color: cs.onTertiary),
                  ),
                ),
            ],
          ),
          Text(place, maxLines: 2, overflow: TextOverflow.ellipsis),
        ],
      );
      final key = Key(desktop ? 'choice-desktop' : 'choice-phone');
      void onPressed() => c.choose(desktop: desktop);
      return OptionButton(
        key: key,
        selected: current,
        onPressed: onPressed,
        child: label,
      );
    }

    return Card(
      key: const Key('position-choice'),
      margin: EdgeInsets.zero,
      color: cs.tertiaryContainer,
      child: Padding(
        padding: const EdgeInsets.fromLTRB(
          Space.s6,
          Space.s6,
          Space.s6,
          Space.s6,
        ),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Text(
              'Your phone and computer stopped at different places. '
              'Continue from:',
              style: tt.bodyMedium?.copyWith(color: cs.onTertiaryContainer),
            ),
            const SizedBox(height: Space.s4),
            option(
              desktop: false,
              device: 'This phone',
              place: where(o.phoneChapter, o.phoneMs),
              newer: !o.desktopNewer,
            ),
            const SizedBox(height: Space.s3),
            option(
              desktop: true,
              device: 'Computer',
              place: where(o.desktopChapter, o.desktopMs),
              newer: o.desktopNewer,
            ),
          ],
        ),
      ),
    );
  }
}

/// Row height of the chapters list (fixed so the current chapter's position
/// is known without laying out the rows above it), grown with the text size
/// so two lines of a large font still fit.
double chapterRowExtent(BuildContext context) =>
    math.max(72.0, MediaQuery.textScalerOf(context).scale(72));

/// Scrolls [controller]'s list so row [index] is in view (centered when
/// there is room) once, right after the first layout.
class _ScrollToCurrent extends StatefulWidget {
  const _ScrollToCurrent({
    required this.controller,
    required this.index,
    required this.extent,
    required this.child,
  });
  final ScrollController controller;
  final int index;
  final double extent;
  final Widget child;

  @override
  State<_ScrollToCurrent> createState() => _ScrollToCurrentState();
}

class _ScrollToCurrentState extends State<_ScrollToCurrent> {
  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addPostFrameCallback((_) {
      final c = widget.controller;
      if (!mounted || !c.hasClients || widget.index < 0) return;
      final p = c.position;
      final want =
          widget.index * widget.extent -
          (p.viewportDimension - widget.extent) / 2;
      c.jumpTo(want.clamp(p.minScrollExtent, p.maxScrollExtent));
    });
  }

  @override
  Widget build(BuildContext context) => widget.child;
}

/// What the player shows besides the place, which alone changes ~10 times a
/// second while playing.
Object _structureKey(PlayerController c) => Object.hashAll([
  c.playing,
  c.state,
  c.error,
  c.errorDetails,
  c.durationMs,
  c.chapterIndex,
  c.streamStatus,
  c.phoneVoice,
  c.speed,
  c.sleep.active,
  c.sleepRemaining?.inSeconds,
  identityHashCode(c.choice),
  c.leftOffMs,
  c.hasPlayed,
  identityHashCode(c.map),
  identityHashCode(c.knownDoc),
  identityHashCode(c.readAlong),
  c.shakeExtensions,
]);

/// "Bella is ready on this phone": the book finished downloading in another
/// voice while the old one is open in the player. Or it got longer.
class _NewVoiceBanner extends StatelessWidget {
  const _NewVoiceBanner(this.c);
  final PlayerController c;

  @override
  Widget build(BuildContext context) {
    final deps = Deps.of(context), host = deps.player;
    return ListenableBuilder(
      listenable: Listenable.merge([deps.downloads, c.moreText]),
      builder: (context, _) {
        final b = deps.downloads.books[c.download.docId];
        final choices = host?.voiceChoices;
        if (c.moreText.value && !(b?.newVoiceReady ?? false)) {
          return NoticeBanner(
            key: const Key('more-text'),
            message: 'There is more of this book now.',
            icon: Icons.auto_stories_rounded,
            actionLabel: 'Load',
            onAction: () => unawaited(
              reopenPlayer(
                Navigator.of(context),
                ModalRoute.of(context)!,
                host!,
                c,
              ),
            ),
          );
        }
        if (b == null || !b.newVoiceReady || choices == null) {
          return const SizedBox.shrink();
        }
        return NoticeBanner(
          key: const Key('new-voice-ready'),
          message: b.replacingVoice
              ? '${choices.nameOf(b.newVoice!)} is ready on this phone.'
              : 'A new version of this book is ready on this phone.',
          icon: b.replacingVoice
              ? Icons.record_voice_over_rounded
              : Icons.auto_stories_rounded,
          actionLabel: 'Switch',
          onAction: () async {
            final nav = Navigator.of(context), route = ModalRoute.of(context)!;
            await host!.phoneVoices?.choose(c.download.docId, phone: false);
            await reopenPlayer(nav, route, host, c);
          },
        );
      },
    );
  }
}

/// The full player slides up from the bottom edge (the mini player's
/// container expanding) with a fade; with system animations off it is
/// instant. Android's predictive back gesture drives the same animation
/// backwards, so the swipe previews the slide-down it commits to
/// ([PlayerBackGesture]).
Route<void> playerRoute(PlayerController controller) =>
    slideUpPlayerRoute(PlayerScreen(controller: controller));

/// Pushes the full player screen for an already-loaded [controller].
/// Not one already closed (another book was opened while it loaded).
Future<void> showPlayer(BuildContext context, PlayerController controller) {
  if (controller.isClosed) return Future<void>.value();
  return Navigator.of(context).push(playerRoute(controller));
}

/// "Try again" after the player failed to open: closes the failed player,
/// opens the same book again and swaps the screen for the new one.
Future<void> retryPlayer(BuildContext context, PlayerController failed) async {
  final host = Deps.maybeOf(context)?.player;
  if (host == null) return;
  final nav = Navigator.of(context);
  final doc = failed.knownDoc;
  final wasPreview = host.preview == failed;
  if (wasPreview) {
    await host.dropPreview(failed);
  } else {
    await host.close();
  }
  final c = failed.isStream && doc != null
      ? await host.openStream(doc, preview: wasPreview)
      : await host.open(failed.download, preview: wasPreview);
  if (c.error == null) unawaited(c.play());
  if (!nav.mounted) return;
  unawaited(nav.pushReplacement(playerRoute(c)));
}

/// Opens [c]'s book again in another prepared voice (see
/// [PlayerHost.reopen]); the new player takes the place of the old one's
/// screen, without a transition.
Future<void> reopenPlayer(
  NavigatorState nav,
  Route<dynamic> route,
  PlayerHost host,
  PlayerController c,
) async {
  final n = await host.reopen(c);
  if (nav.mounted && route.isActive) {
    nav.replace(oldRoute: route, newRoute: playerRoute(n));
  } else {
    await host.dropPreview(n);
  }
}
