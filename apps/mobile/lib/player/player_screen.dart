import 'dart:math' as math;

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';

import '../app.dart';
import '../connect/connect_ui.dart';
import '../widgets/cover.dart';
import '../widgets/error_state.dart';
import '../theme/kotoba_theme.dart' show kotobaOverlayStyle;
import '../widgets/skeleton.dart';
import 'logic/stream_plan.dart' show StreamStatus;
import 'logic/timeline_map.dart';
import 'player_controller.dart';
import 'player_entry.dart';
import 'player_parts.dart';
import 'logic/speed.dart';
import 'skip_icon.dart';
import 'read_along_view.dart';
import '../widgets/top_snack_bar.dart';
import 'bookmark_button.dart';

String speedLabel(double s) => speedMultiplierText(s);

class PlayerScreen extends StatefulWidget {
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

  void _onTextScrolled(bool scrolled) {
    if (scrolled == _compact) return;
    WidgetsBinding.instance.addPostFrameCallback((_) {
      if (mounted && scrolled != _compact) setState(() => _compact = scrolled);
    });
  }

  PlayerController get c => widget.controller;

  int _shakeSeen = 0;

  void _onShakeExtended() {
    if (c.shakeExtensions == _shakeSeen) return;
    _shakeSeen = c.shakeExtensions;
    ScaffoldMessenger.maybeOf(context)?.showSnackBar(
      playerSnackBar(
        context,
        'Sleep timer extended',
        duration: const Duration(seconds: 2),
      ),
    );
  }

  @override
  void initState() {
    super.initState();
    _shakeSeen = c.shakeExtensions;
    c.addListener(_onShakeExtended);
  }

  @override
  void didUpdateWidget(PlayerScreen old) {
    super.didUpdateWidget(old);
    if (old.controller != widget.controller) {
      old.controller.removeListener(_onShakeExtended);
      _shakeSeen = c.shakeExtensions;
      c.addListener(_onShakeExtended);
    }
  }

  @override
  void dispose() {
    c.removeListener(_onShakeExtended);
    super.dispose();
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
    final cs = Theme.of(context).colorScheme;
    // Also rebuild when the app state changes: the skip intervals live there.
    final app = Deps.maybeOf(context)?.app;
    return ListenableBuilder(
      listenable: app == null ? c : Listenable.merge([c, app]),
      builder: (context, _) {
        final dur = c.durationMs;
        final pos = (_drag ?? c.positionMs.toDouble()).clamp(
          0.0,
          dur > 0 ? dur.toDouble() : 1.0,
        );
        final dark = Theme.of(context).brightness == Brightness.dark;
        return AnnotatedRegion<SystemUiOverlayStyle>(
          value: kotobaOverlayStyle(dark ? Brightness.dark : Brightness.light),
          child: Scaffold(
            appBar: AppBar(
              backgroundColor: Colors.transparent,
              scrolledUnderElevation: 0,
              centerTitle: true,
              leading: IconButton(
                key: const Key('player-close'),
                icon: const Icon(Icons.keyboard_arrow_down_rounded, size: 28),
                tooltip: 'Close',
                onPressed: () => Navigator.of(context).maybePop(),
              ),
              actions: [
                const DevicesButton(),
                PopupMenuButton<String>(
                  key: const Key('more'),
                  tooltip: 'More',
                  icon: const Icon(Icons.more_vert_rounded),
                  onSelected: (v) async {
                    if (v == 'stop') {
                      final host = Deps.maybeOf(context)?.player;
                      final nav = Navigator.of(context);
                      await host?.close();
                      if (nav.mounted) nav.maybePop();
                    }
                  },
                  itemBuilder: (_) => const [
                    PopupMenuItem(
                      key: Key('more-stop'),
                      value: 'stop',
                      child: Text('Stop playback'),
                    ),
                  ],
                ),
                const SizedBox(width: 4),
              ],
            ),
            body: SafeArea(
              top: false,
              child: LayoutBuilder(
                builder: (context, box) {
                  final controls = _controls(context, cs, dur, pos);
                  final banners = _banners(context);
                  // Short screens (landscape): one scrolling page.
                  if (box.maxHeight < 520) {
                    return ListView(
                      padding: const EdgeInsets.only(bottom: 16),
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
                            : SingleChildScrollView(
                                padding: const EdgeInsets.only(top: 8),
                                child: Column(
                                  children: [
                                    _bigCover(bigCover, box.maxHeight * 0.42),
                                    const SizedBox(height: 20),
                                    _titleBlock(
                                      context,
                                      center: true,
                                      compact: false,
                                    ),
                                  ],
                                ),
                              ),
                      ),
                      Padding(
                        padding: const EdgeInsets.only(bottom: 8),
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
        borderRadius: BorderRadius.circular(8),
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

  /// Inline notices above the player: the desktop's offered position and the
  /// streaming connection status.
  List<Widget> _banners(BuildContext context) {
    final status = c.streamStatus;
    final msg = switch (status) {
      StreamStatus.offline => 'Lost connection to Kotoba — retrying…',
      _ => c.streamMessage,
    };
    return [
      if (c.offer != null)
        Padding(
          padding: const EdgeInsets.fromLTRB(16, 0, 16, 4),
          child: _OfferCard(c),
        ),
      if (msg != null && c.error == null)
        PlayerBanner(
          key: const Key('stream-status'),
          message: msg,
          icon: status == StreamStatus.waiting
              ? Icons.hourglass_empty_rounded
              : status == StreamStatus.notSaved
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
          c.download.docTitle,
          key: const Key('player-headline'),
          maxLines: center ? 3 : (compact ? 1 : 2),
          overflow: TextOverflow.ellipsis,
          textAlign: center ? TextAlign.center : TextAlign.start,
          style: center ? tt.headlineSmall : tt.titleMedium,
        ),
        const SizedBox(height: 4),
        if (chapter.isNotEmpty)
          Text(
            chapter,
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
            padding: const EdgeInsets.only(top: 4),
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
        padding: const EdgeInsets.symmetric(horizontal: 24),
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
        padding: const EdgeInsets.fromLTRB(24, 4, 24, 8),
        child: Row(
          crossAxisAlignment: CrossAxisAlignment.center,
          children: [
            CoverImage.id(
              c.download.docId,
              width: compact ? 32 : 48,
              height: compact ? 44 : 64,
              natural: true,
            ),
            const SizedBox(width: 12),
            Expanded(child: texts),
          ],
        ),
      ),
    );
  }

  List<Widget> _controls(
    BuildContext context,
    ColorScheme cs,
    int dur,
    double pos,
  ) {
    final tt = Theme.of(context).textTheme;
    final timeStyle = tt.labelSmall?.copyWith(
      color: cs.onSurfaceVariant,
      fontFeatures: const [FontFeature.tabularFigures()],
    );
    final waiting = c.loading && c.error == null && dur == 0;
    final busy = c.loading && c.error == null;
    final seekTheme = SliderTheme.of(context).copyWith(
      trackHeight: 3,
      activeTrackColor: cs.primary,
      inactiveTrackColor: cs.outlineVariant,
      thumbColor: cs.primary,
      overlayColor: cs.primary.withValues(alpha: 0.12),
      trackShape: const RoundedRectSliderTrackShape(),
      thumbShape: RoundSliderThumbShape(
        enabledThumbRadius: _drag == null ? 4 : 8,
        elevation: 0,
        pressedElevation: 0,
      ),
      overlayShape: const RoundSliderOverlayShape(overlayRadius: 16),
    );
    Widget seek;
    if (waiting) {
      seek = const Padding(
        key: Key('seek-skeleton'),
        padding: EdgeInsets.symmetric(horizontal: 24, vertical: 22),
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
                    const inset = 16.0;
                    final x =
                        inset +
                        (c.leftOffMs! / dur).clamp(0.0, 1.0) *
                            (box.maxWidth - 2 * inset);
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
                                color: cs.onSurfaceVariant,
                                borderRadius: BorderRadius.circular(1),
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
    const gap = SizedBox(width: 4);
    return [
      Padding(padding: const EdgeInsets.symmetric(horizontal: 8), child: seek),
      Padding(
        padding: const EdgeInsets.symmetric(horizontal: 24),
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
                    formatHms(pos.round()),
                    key: const Key('elapsed'),
                    style: timeStyle,
                  ),
                  Text(
                    c.isStream
                        ? approxLeft(dur - pos.round())
                        : '-${formatHms(dur - pos.round())}',
                    key: const Key('remaining'),
                    style: timeStyle,
                  ),
                ],
              ),
      ),
      const SizedBox(height: 8),
      Row(
        mainAxisAlignment: MainAxisAlignment.center,
        children: [
          IconButton(
            key: const Key('prev-chapter'),
            tooltip: 'Previous chapter',
            iconSize: 28,
            style: IconButton.styleFrom(minimumSize: const Size(52, 52)),
            icon: const Icon(Icons.skip_previous_rounded),
            onPressed: c.hasChapters ? c.previousChapter : null,
          ),
          IconButton(
            key: const Key('skip-back'),
            tooltip: 'Back ${c.skipBack.inSeconds} seconds',
            iconSize: 32,
            style: IconButton.styleFrom(minimumSize: const Size(52, 52)),
            icon: SkipIcon(seconds: c.skipBack.inSeconds, forward: false),
            onPressed: c.rewind,
          ),
          gap,
          IconButton.filled(
            key: const Key('play-pause'),
            tooltip: c.playing ? 'Pause' : 'Play',
            iconSize: 40,
            style: IconButton.styleFrom(
              fixedSize: const Size(72, 72),
              disabledBackgroundColor: busy ? cs.primary : null,
              disabledForegroundColor: busy ? cs.onPrimary : null,
            ),
            icon: busy
                ? SizedBox(
                    width: 32,
                    height: 32,
                    child: CircularProgressIndicator(
                      strokeWidth: 3,
                      color: cs.onPrimary,
                    ),
                  )
                : Icon(
                    c.playing ? Icons.pause_rounded : Icons.play_arrow_rounded,
                  ),
            // A streamed book can be paused while it waits.
            onPressed: c.error != null || (c.loading && !c.isStream)
                ? null
                : c.togglePlay,
          ),
          gap,
          IconButton(
            key: const Key('skip-fwd'),
            tooltip: 'Forward ${c.skipForward.inSeconds} seconds',
            iconSize: 32,
            style: IconButton.styleFrom(minimumSize: const Size(52, 52)),
            icon: SkipIcon(seconds: c.skipForward.inSeconds, forward: true),
            onPressed: c.forward,
          ),
          IconButton(
            key: const Key('next-chapter'),
            tooltip: 'Next chapter',
            iconSize: 28,
            style: IconButton.styleFrom(minimumSize: const Size(52, 52)),
            icon: const Icon(Icons.skip_next_rounded),
            onPressed: c.hasChapters ? c.nextChapter : null,
          ),
        ],
      ),
      const SizedBox(height: 8),
      Padding(
        padding: const EdgeInsets.symmetric(horizontal: 16),
        child: Wrap(
          alignment: WrapAlignment.center,
          crossAxisAlignment: WrapCrossAlignment.center,
          spacing: 8,
          runSpacing: 4,
          children: [
            ActionChip(
              key: const Key('speed'),
              avatar: const Icon(Icons.speed_rounded, size: 18),
              label: Text(speedLabel(c.speed)),
              onPressed: () => _speedSheet(context),
            ),
            if (c.hasChapters)
              ActionChip(
                key: const Key('chapters'),
                avatar: const Icon(Icons.list_rounded, size: 18),
                label: const Text('Chapters'),
                onPressed: () => _chapterSheet(context),
              ),
            ActionChip(
              key: const Key('sleep'),
              avatar: Icon(
                c.sleep.active ? Icons.bedtime_rounded : Icons.bedtime_outlined,
                size: 18,
              ),
              label: Text(
                c.sleepRemaining == null
                    ? 'Sleep'
                    : formatHms(c.sleepRemaining!.inMilliseconds),
              ),
              onPressed: () => _sleepSheet(context),
            ),
            if (c.readAlong != null)
              FilterChip(
                key: const Key('read-along-toggle'),
                tooltip: _showText ? 'Hide text' : 'Show text',
                avatar: const Icon(Icons.subject_rounded, size: 18),
                label: const Text('Text'),
                selected: _showText,
                showCheckmark: false,
                onSelected: (v) => setState(() => _showText = v),
              ),
            BookmarkChip(controller: c),
          ],
        ),
      ),
    ];
  }

  void _speedSheet(BuildContext context) {
    showModalBottomSheet<void>(
      context: context,
      builder: (ctx) => SafeArea(
        child: Padding(
          padding: const EdgeInsets.all(16),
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
                const SizedBox(height: 8),
                Wrap(
                  spacing: 8,
                  runSpacing: 8,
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
      ),
    );
  }

  void _chapterSheet(BuildContext context) {
    final cur = c.chapterIndex;
    showModalBottomSheet<void>(
      context: context,
      isScrollControlled: true,
      builder: (ctx) => DraggableScrollableSheet(
        expand: false,
        initialChildSize: 0.7,
        builder: (ctx, scroll) => _ScrollToCurrent(
          controller: scroll,
          index: cur,
          extent: _kChapterRowExtent,
          child: ListView.builder(
            controller: scroll,
            itemExtent: _kChapterRowExtent,
            itemCount: c.chapters.length,
            itemBuilder: (ctx, i) {
              final ch = c.chapters[i];
              final selected = i == cur;
              return ListTile(
                key: Key('chapter-$i'),
                selected: selected,
                selectedTileColor: Theme.of(ctx).colorScheme.secondaryContainer,
                leading: selected ? const Icon(Icons.graphic_eq_rounded) : null,
                title: Text(ch.title),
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
    );
  }

  void _sleepSheet(BuildContext context) {
    showModalBottomSheet<void>(
      context: context,
      isScrollControlled: true,
      builder: (ctx) => SafeArea(
        // Eight presets plus cancel outgrow a small screen: scroll.
        child: SingleChildScrollView(
          child: Column(
            mainAxisSize: MainAxisSize.min,
            children: [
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

class _OfferCard extends StatelessWidget {
  const _OfferCard(this.c);
  final PlayerController c;
  @override
  Widget build(BuildContext context) {
    final o = c.offer!;
    final where = [
      if (o.chapterTitle != null) o.chapterTitle!,
      formatHms(o.ms),
    ].join(' · ');
    return Card(
      margin: EdgeInsets.zero,
      color: Theme.of(context).colorScheme.tertiaryContainer,
      child: Padding(
        padding: const EdgeInsets.fromLTRB(16, 12, 8, 8),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Row(
              children: [
                Expanded(
                  child: Text(
                    'On your computer: $where',
                    key: const Key('offer-text'),
                  ),
                ),
                if (o.newer)
                  Container(
                    key: const Key('offer-newer'),
                    margin: const EdgeInsets.only(left: 8),
                    padding: const EdgeInsets.symmetric(
                      horizontal: 8,
                      vertical: 2,
                    ),
                    decoration: BoxDecoration(
                      color: Theme.of(context).colorScheme.tertiary,
                      borderRadius: BorderRadius.circular(8),
                    ),
                    child: Text(
                      'newer',
                      style: TextStyle(
                        fontSize: 12,
                        color: Theme.of(context).colorScheme.onTertiary,
                      ),
                    ),
                  ),
              ],
            ),
            Row(
              mainAxisAlignment: MainAxisAlignment.end,
              children: [
                TextButton(
                  onPressed: c.dismissOffer,
                  child: const Text('Dismiss'),
                ),
                FilledButton(
                  key: const Key('offer-jump'),
                  onPressed: c.acceptOffer,
                  child: const Text('Jump'),
                ),
              ],
            ),
          ],
        ),
      ),
    );
  }
}

/// Streamed books' total length is an estimate that shifts as chunks get
/// synthesized, so show the time left roughly: "~15 h left", "~40 min left".
String approxLeft(int leftMs) {
  final min = (leftMs / 60000).round();
  if (min < 1) return 'less than a minute left';
  if (min < 90) return '~$min min left';
  final h = (leftMs / 3600000);
  return h < 10 ? '~${h.toStringAsFixed(1)} h left' : '~${h.round()} h left';
}

/// Row height of the chapters list (fixed so the current chapter's position
/// is known without laying out the rows above it).
const _kChapterRowExtent = 72.0;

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
