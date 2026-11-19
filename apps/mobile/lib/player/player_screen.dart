import 'package:flutter/material.dart';

import '../widgets/cover.dart';
import 'logic/stream_plan.dart' show StreamStatus;
import 'logic/timeline_map.dart';
import 'player_controller.dart';
import 'read_along_view.dart';

String speedLabel(double s) {
  final t = s
      .toStringAsFixed(2)
      .replaceFirst(RegExp(r'0+$'), '')
      .replaceFirst(RegExp(r'\.$'), '');
  return '$t×';
}

class PlayerScreen extends StatefulWidget {
  const PlayerScreen({super.key, required this.controller});
  final PlayerController controller;
  @override
  State<PlayerScreen> createState() => _PlayerScreenState();
}

class _PlayerScreenState extends State<PlayerScreen> {
  double? _drag;

  /// The text is scrolled away from its top: shrink the header to give it room.
  bool _compact = false;

  void _onTextScrolled(bool scrolled) {
    if (scrolled == _compact) return;
    WidgetsBinding.instance.addPostFrameCallback((_) {
      if (mounted && scrolled != _compact) setState(() => _compact = scrolled);
    });
  }

  PlayerController get c => widget.controller;

  @override
  Widget build(BuildContext context) {
    final cs = Theme.of(context).colorScheme;
    return ListenableBuilder(
      listenable: c,
      builder: (context, _) {
        final dur = c.durationMs;
        final pos = (_drag ?? c.positionMs.toDouble()).clamp(
          0.0,
          dur > 0 ? dur.toDouble() : 1.0,
        );
        return Scaffold(
          body: SafeArea(
            child: LayoutBuilder(
              builder: (context, box) {
                final controls = _controls(context, cs, dur, pos);
                final text = c.readAlong == null
                    ? null
                    : ReadAlongView(controller: c, onScrolled: _onTextScrolled);
                final header = _header(context, cs);
                // Short screens (landscape): one scrolling page.
                if (box.maxHeight < 520) {
                  return ListView(
                    padding: const EdgeInsets.fromLTRB(4, 12, 16, 16),
                    children: [
                      header,
                      if (text != null) SizedBox(height: 260, child: text),
                      ...controls,
                    ],
                  );
                }
                return Column(
                  children: [
                    // The cover sits flush with the status bar otherwise.
                    const SizedBox(height: 12),
                    ConstrainedBox(
                      constraints: BoxConstraints(
                        maxHeight: box.maxHeight * 0.4,
                      ),
                      child: SingleChildScrollView(
                        padding: const EdgeInsets.fromLTRB(4, 0, 16, 0),
                        child: header,
                      ),
                    ),
                    Expanded(
                      child: text ?? Center(child: _Cover(c.download.docId)),
                    ),
                    Material(
                      color: cs.surfaceContainer,
                      child: Padding(
                        padding: const EdgeInsets.fromLTRB(16, 4, 16, 8),
                        child: Column(
                          mainAxisSize: MainAxisSize.min,
                          children: controls,
                        ),
                      ),
                    ),
                  ],
                );
              },
            ),
          ),
        );
      },
    );
  }

  Widget _header(BuildContext context, ColorScheme cs) {
    final compact = _compact && c.readAlong != null;
    final tt = Theme.of(context).textTheme;
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        if (c.offer != null)
          Padding(
            padding: const EdgeInsets.only(left: 12, bottom: 4),
            child: _OfferCard(c),
          ),
        if (c.error != null)
          Padding(
            padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 8),
            child: Text(c.error!, style: TextStyle(color: cs.error)),
          ),
        if (c.streamMessage != null)
          Padding(
            padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 8),
            child: Text(
              c.streamMessage!,
              key: const Key('stream-status'),
              textAlign: TextAlign.center,
              style: TextStyle(
                color:
                    (c.streamStatus == StreamStatus.waiting ||
                        c.streamStatus == StreamStatus.notSaved)
                    ? cs.primary
                    : cs.error,
              ),
            ),
          ),
        AnimatedSize(
          duration: const Duration(milliseconds: 200),
          curve: Curves.easeOutCubic,
          alignment: Alignment.topLeft,
          child: Row(
            crossAxisAlignment: CrossAxisAlignment.center,
            children: [
              IconButton(
                key: const Key('player-close'),
                icon: const Icon(Icons.keyboard_arrow_down),
                tooltip: 'Close',
                onPressed: () => Navigator.of(context).maybePop(),
              ),
              if (c.readAlong != null) ...[
                CoverImage.id(
                  c.download.docId,
                  width: compact ? 28 : 52,
                  height: compact ? 42 : 76,
                  natural: true,
                ),
                const SizedBox(width: 12),
              ],
              Expanded(
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    // Book title small, the chapter (the useful part) gets
                    // the room: neither is cut to one line.
                    Text(
                      c.download.docTitle,
                      key: const Key('player-title'),
                      maxLines: compact ? 1 : 2,
                      overflow: TextOverflow.ellipsis,
                      style: tt.bodySmall?.copyWith(color: cs.onSurfaceVariant),
                    ),
                    if ((c.chapterTitle ?? '').isNotEmpty)
                      Text(
                        c.chapterTitle!,
                        key: const Key('chapter-title'),
                        maxLines: 2,
                        overflow: TextOverflow.ellipsis,
                        style: compact ? tt.titleSmall : tt.titleMedium,
                      ),
                    if (!compact && c.leftOffLabel != null)
                      Padding(
                        padding: const EdgeInsets.only(top: 2),
                        child: Text(
                          'You left off at ${c.leftOffLabel}',
                          key: const Key('left-off-line'),
                          style: tt.bodySmall?.copyWith(color: cs.primary),
                        ),
                      ),
                  ],
                ),
              ),
            ],
          ),
        ),
        const SizedBox(height: 4),
      ],
    );
  }

  List<Widget> _controls(
    BuildContext context,
    ColorScheme cs,
    int dur,
    double pos,
  ) {
    return [
      const SizedBox(height: 12),
      Stack(
        alignment: Alignment.center,
        children: [
          SliderTheme(
            data: SliderTheme.of(context).copyWith(
              overlayShape: const RoundSliderOverlayShape(overlayRadius: 16),
            ),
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
                          left: x - 1.5,
                          top: box.maxHeight / 2 - 11,
                          child: Semantics(
                            label: 'Left-off point, ${c.leftOffLabel}',
                            child: Container(
                              key: const Key('left-off-marker'),
                              width: 3,
                              height: 22,
                              decoration: BoxDecoration(
                                color: cs.tertiary,
                                borderRadius: BorderRadius.circular(2),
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
      ),
      Padding(
        padding: const EdgeInsets.symmetric(horizontal: 16),
        child: Row(
          mainAxisAlignment: MainAxisAlignment.spaceBetween,
          children: [
            Text(formatHms(pos.round()), key: const Key('elapsed')),
            Text(
              c.isStream
                  ? approxLeft(dur - pos.round())
                  : '-${formatHms(dur - pos.round())}',
              key: const Key('remaining'),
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
            icon: const Icon(Icons.skip_previous),
            onPressed: c.hasChapters ? c.previousChapter : null,
          ),
          IconButton(
            key: const Key('back-30'),
            tooltip: 'Back 30 seconds',
            iconSize: 36,
            icon: const Icon(Icons.replay_30),
            onPressed: c.rewind,
          ),
          const SizedBox(width: 4),
          IconButton.filled(
            key: const Key('play-pause'),
            tooltip: c.playing ? 'Pause' : 'Play',
            iconSize: 44,
            icon: c.loading && c.error == null
                ? SizedBox(
                    width: 44,
                    height: 44,
                    child: Padding(
                      padding: const EdgeInsets.all(8),
                      child: CircularProgressIndicator(
                        strokeWidth: 3,
                        color: cs.onPrimary,
                      ),
                    ),
                  )
                : Icon(c.playing ? Icons.pause : Icons.play_arrow),
            // A streamed book can be paused while it waits.
            onPressed: c.error != null || (c.loading && !c.isStream)
                ? null
                : c.togglePlay,
          ),
          const SizedBox(width: 4),
          IconButton(
            key: const Key('fwd-30'),
            tooltip: 'Forward 30 seconds',
            iconSize: 36,
            icon: const Icon(Icons.forward_30),
            onPressed: c.forward,
          ),
          IconButton(
            key: const Key('next-chapter'),
            tooltip: 'Next chapter',
            icon: const Icon(Icons.skip_next),
            onPressed: c.hasChapters ? c.nextChapter : null,
          ),
        ],
      ),
      const SizedBox(height: 12),
      Row(
        mainAxisAlignment: MainAxisAlignment.spaceEvenly,
        children: [
          TextButton.icon(
            key: const Key('speed'),
            icon: const Icon(Icons.speed),
            label: Text(speedLabel(c.speed)),
            onPressed: () => _speedSheet(context),
          ),
          if (c.hasChapters)
            TextButton.icon(
              key: const Key('chapters'),
              icon: const Icon(Icons.list),
              label: const Text('Chapters'),
              onPressed: () => _chapterSheet(context),
            ),
          TextButton.icon(
            key: const Key('sleep'),
            icon: Icon(c.sleep.active ? Icons.bedtime : Icons.bedtime_outlined),
            label: Text(
              c.sleepRemaining == null
                  ? 'Sleep'
                  : formatHms(c.sleepRemaining!.inMilliseconds),
            ),
            onPressed: () => _sleepSheet(context),
          ),
        ],
      ),
    ];
  }

  void _speedSheet(BuildContext context) {
    showModalBottomSheet<void>(
      context: context,
      builder: (ctx) => SafeArea(
        child: Padding(
          padding: const EdgeInsets.all(16),
          child: Wrap(
            spacing: 8,
            runSpacing: 8,
            children: [
              for (final s in speedSteps)
                ChoiceChip(
                  key: Key('speed-$s'),
                  label: Text(speedLabel(s)),
                  selected: c.speed == s,
                  onSelected: (_) {
                    c.setSpeed(s);
                    Navigator.pop(ctx);
                  },
                ),
            ],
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
                leading: selected ? const Icon(Icons.graphic_eq) : null,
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
      builder: (ctx) => SafeArea(
        child: Column(
          mainAxisSize: MainAxisSize.min,
          children: [
            for (final m in const [15, 30, 45, 60])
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
                leading: const Icon(Icons.close),
                title: const Text('Cancel timer'),
                onTap: () {
                  c.cancelSleep();
                  Navigator.pop(ctx);
                },
              ),
          ],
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

class _Cover extends StatelessWidget {
  const _Cover(this.docId);
  final String docId;
  @override
  Widget build(BuildContext context) =>
      CoverImage.id(docId, width: 220, height: 280, natural: true);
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
