import 'dart:async';

import 'package:flutter/material.dart';

import '../app.dart';
import '../logic/download_text.dart';
import '../logic/history.dart';
import '../logic/labels.dart';
import '../player/left_off_text.dart';
import '../theme/tokens.dart';
import '../widgets/cover.dart';
import '../player/player_entry.dart';
import '../protocol/friendly_error.dart';
import '../protocol/models.dart';
import '../state/chunk_downloader.dart';
import '../state/download_manager.dart';
import '../state/export_tracker.dart';
import '../storage/download.dart';
import '../widgets/confirm_stop.dart';
import '../widgets/connection_banner.dart';
import '../theme/kotoba_theme.dart' show inactiveTrack;
import '../widgets/export_error.dart';
import '../ui/ui.dart';
import 'home_shell.dart' show homeTab, kDownloadsTab, kLibraryTab;
import 'library_screen.dart' show ComputerScope, openComputerBooks;

class DownloadsScreen extends StatefulWidget {
  const DownloadsScreen({super.key});

  @override
  State<DownloadsScreen> createState() => _DownloadsScreenState();
}

class _DownloadsScreenState extends State<DownloadsScreen>
    with WidgetsBindingObserver {
  /// The desktop's view of each book (reading progress / finished, author),
  /// the same data the library rows use. Loaded while connected.
  Map<String, DocSummary> _docs = {};
  bool _loaded = false, _loading = false;

  /// What the computer is preparing (`GET /api/generation`), refreshed every
  /// [_queueEvery] while this tab is showing; null when unknown (offline, or
  /// a desktop too old to share it).
  DesktopQueue? _queue;
  Timer? _queueTimer;
  bool _queueBusy = false;
  static const _queueEvery = Duration(seconds: 4);

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addObserver(this);
    homeTab.addListener(_onTab);
    _onTab();
  }

  @override
  void dispose() {
    WidgetsBinding.instance.removeObserver(this);
    homeTab.removeListener(_onTab);
    _queueTimer?.cancel();
    super.dispose();
  }

  @override
  void didChangeAppLifecycleState(AppLifecycleState state) => _onTab();

  /// Polls the desktop queue only while the Downloads tab is in front and
  /// the app is on screen.
  void _onTab() {
    final onScreen =
        WidgetsBinding.instance.lifecycleState != AppLifecycleState.paused &&
        WidgetsBinding.instance.lifecycleState != AppLifecycleState.hidden;
    if (homeTab.value == kDownloadsTab && onScreen) {
      _queueTimer ??= Timer.periodic(_queueEvery, (_) => _loadQueue());
      WidgetsBinding.instance.addPostFrameCallback((_) => _loadQueue());
    } else {
      _queueTimer?.cancel();
      _queueTimer = null;
    }
  }

  Future<void> _loadQueue() async {
    if (!mounted || _queueBusy) return;
    final app = Deps.of(context).app;
    final api = app.api;
    if (api == null || !app.isConnected) {
      if (_queue != null) setState(() => _queue = null);
      return;
    }
    _queueBusy = true;
    try {
      final q = await api.desktopQueue();
      if (mounted) setState(() => _queue = q);
    } catch (_) {
      // Offline or an older desktop: the section just doesn't show.
      if (mounted && _queue != null) setState(() => _queue = null);
    } finally {
      _queueBusy = false;
    }
  }

  Future<void> _loadDocs() async {
    final app = Deps.of(context).app;
    final api = app.api;
    if (api == null || _loading) return;
    _loading = true;
    try {
      final docs = await api.listDocs();
      if (mounted) {
        setState(() {
          _docs = {for (final d in docs) d.id: d};
          _loaded = true;
        });
      }
    } catch (_) {
      // Offline or an error: rows fall back to the phone's own position.
    } finally {
      _loading = false;
    }
  }

  @override
  Widget build(BuildContext context) {
    final deps = Deps.of(context);
    final dm = deps.downloads;
    final tracker = deps.tracker;
    // The computer's library as the app keeps it, up to date with what is
    // changed elsewhere (finished on the phone, say); else read here.
    final computer = ComputerScope.maybeOf(context);
    return Scaffold(
      appBar: AppBar(
        title: const Text('Downloads'),
        actions: const [ConnectionDot()],
      ),
      // The list's shape only; rows with progress listen for themselves
      // (the manager ticks with every saved part).
      body: ListenableBuilder(
        listenable: Listenable.merge([dm.layout, tracker, deps.app, computer]),
        builder: (context, _) {
          final connected = deps.app.isConnected;
          final shared = computer?.docs;
          final docs = shared == null
              ? _docs
              : {for (final d in shared) d.id: d};
          if (!connected) {
            _loaded = false;
          } else if (computer == null && !_loaded && !_loading) {
            WidgetsBinding.instance.addPostFrameCallback((_) {
              if (mounted) _loadDocs();
            });
          }
          final queue = connected ? _queue : null;
          String? author(String id) => docs[id]?.author;

          // Audiobook files the computer is making for this phone. One that
          // is done and being downloaded shows once, under "Downloading".
          final exports = [
            for (final e in tracker.exports)
              if (!(e.isDone &&
                  dm.active[e.jobId]?.status == ActiveStatus.running))
                e,
          ];
          final transfers = dm.active.values.toList();
          // Books saved part by part, by what they are waiting on: parts
          // coming to the phone, the computer making the rest, or the user.
          final downloading = <BookDownloader>[];
          final queued = <BookDownloader>[];
          final waiting = <BookDownloader>[];
          final paused = <BookDownloader>[];
          for (final b in dm.books.values) {
            if (b.isComplete || dm.sentAll(b.docId)) continue;
            if (b.status == BookDownloadStatus.paused) {
              paused.add(b);
            } else if (b.status == BookDownloadStatus.queued) {
              queued.add(b);
            } else if (b.status == BookDownloadStatus.waiting) {
              waiting.add(b);
            } else {
              downloading.add(b);
            }
          }
          // In the computer's queue order; then any it is not preparing.
          int rank(BookDownloader b) =>
              queue?.itemFor(b.docId)?.position ?? 1 << 20;
          waiting.sort((a, b) => rank(a).compareTo(rank(b)));
          int line(BookDownloader b) =>
              dm.transferSlots.placeInLine(b) ?? 1 << 20;
          queued.sort((a, b) => line(a).compareTo(line(b)));
          final onPhone = dm.books.keys.toSet();
          final queueOnly = [
            for (final i in queue?.items ?? const <DesktopQueueItem>[])
              if (!onPhone.contains(i.docId)) i,
          ];
          final entries = _entries(dm);

          final preparingCount =
              exports.length + waiting.length + queueOnly.length;
          final downloadingCount = transfers.length + downloading.length;
          if (preparingCount +
                      downloadingCount +
                      queued.length +
                      paused.length ==
                  0 &&
              entries.isEmpty) {
            final cs = Theme.of(context).colorScheme;
            return Center(
              child: Padding(
                padding: const EdgeInsets.all(32),
                child: Column(
                  mainAxisSize: MainAxisSize.min,
                  children: [
                    Icon(
                      Icons.download_for_offline_outlined,
                      size: 32,
                      color: cs.onSurfaceVariant,
                    ),
                    const SizedBox(height: 16),
                    Text(
                      deps.app.isPaired
                          ? 'Nothing on this phone yet'
                          : 'No downloads',
                      textAlign: TextAlign.center,
                      style: Theme.of(context).textTheme.titleMedium,
                    ),
                    const SizedBox(height: 8),
                    Text(
                      deps.app.isPaired
                          ? "To get books from your computer, tap its name "
                                'at the top of the Library. What you get '
                                'shows here until it is on this phone.'
                          : 'This is for audio that Kotoba makes on a paired '
                                'computer. The books you add on this phone '
                                'are in the Library.',
                      textAlign: TextAlign.center,
                      style: Theme.of(context).textTheme.bodyMedium?.copyWith(
                        color: cs.onSurfaceVariant,
                      ),
                    ),
                    const SizedBox(height: 24),
                    if (deps.app.isConnected)
                      FilledButton(
                        key: const Key('get-from-computer'),
                        onPressed: () => openComputerBooks(context),
                        child: const Text('Get books from your computer'),
                      )
                    else
                      FilledButton(
                        key: const Key('go-to-library'),
                        onPressed: () => homeTab.value = kLibraryTab,
                        child: const Text('Go to Library'),
                      ),
                  ],
                ),
              ),
            );
          }
          // Like the desktop's Queue: what the computer is making right now
          // in a raised card, then the rest of its line in order.
          final held = queue != null && (queue.paused || queue.downloadsPaused);
          final preparing = <Widget>[
            for (final e in exports) _ExportRow(e, author: author(e.docId)),
          ];
          final upNext = <(int, Widget)>[];
          for (final b in waiting) {
            final row = _PartsRow(b, author: author(b.docId), queue: queue);
            final item = queue?.itemFor(b.docId);
            if (item == null || item.isGenerating) {
              preparing.add(row);
            } else {
              upNext.add((item.position, row));
            }
          }
          for (final i in queueOnly) {
            final row = _QueueRow(i, queue: queue!, author: author(i.docId));
            if (i.isGenerating) {
              preparing.add(row);
            } else {
              upNext.add((i.position, row));
            }
          }
          upNext.sort((a, b) => a.$1.compareTo(b.$1));

          final n = entries.map((g) => g.docId).toSet().length;
          final rows = <Widget>[
            if (preparing.isNotEmpty)
              _Card(
                title: held && queue.paused ? 'On hold' : 'Preparing',
                count: preparing.length,
                note: held ? _QueueHeldNote(queue) : null,
                children: preparing,
              ),
            if (downloadingCount > 0) ...[
              _Header('Downloading', count: downloadingCount),
              if (!dm.backgroundAllowed)
                ListTile(
                  key: const Key('background-hint'),
                  dense: true,
                  leading: const Icon(Icons.info_outline_rounded),
                  title: const Text(
                    'Downloads may pause when the screen is off.',
                  ),
                  trailing: TextButton(
                    onPressed: dm.requestBackgroundAllowance,
                    child: const Text('Settings'),
                  ),
                ),
              for (final a in transfers) _TransferRow(a),
              for (final b in downloading)
                _PartsRow(b, author: author(b.docId), queue: queue),
            ],
            if (queued.isNotEmpty) ...[
              _Header('Queued', count: queued.length),
              for (final b in queued)
                _PartsRow(b, author: author(b.docId), queue: queue),
            ],
            if (upNext.isNotEmpty) ...[
              _Header('Up next', count: upNext.length),
              if (held && preparing.isEmpty) _QueueHeldNote(queue),
              for (final (_, w) in upNext) w,
            ],
            if (paused.isNotEmpty) ...[
              _Header('Paused', count: paused.length),
              for (final b in paused) _PartsRow(b, author: author(b.docId)),
            ],
            if (entries.isNotEmpty) ...[
              _Header(
                'On this phone',
                trailing: ListenableBuilder(
                  listenable: dm,
                  builder: (context, _) => Text(
                    // These books only: the ones still downloading have
                    // their own size on their rows (Settings has the total).
                    '$n ${n == 1 ? 'book' : 'books'} · '
                    '${formatBytes(entries.fold<int>(0, (a, g) => a + g.bytes))}',
                    key: const Key('storage-total'),
                  ),
                ),
              ),
              // A book's files together: chapter files under the book,
              // not as books of their own with the same title.
              for (final (i, g) in _byBook(entries).indexed)
                _BookTile(
                  g,
                  desktopDoc: connected ? docs[g.docId] : null,
                  part: i > 0 && _byBook(entries)[i - 1].docId == g.docId,
                ),
            ],
          ];
          // Rows are built as they scroll into view.
          return ListView.builder(
            padding: const EdgeInsets.only(bottom: 24),
            itemCount: rows.length,
            itemBuilder: (context, i) => rows[i],
          );
        },
      ),
    );
  }
}

/// A section title like the desktop's Queue: "Up next  3 ────────".
class _Header extends StatelessWidget {
  const _Header(this.text, {this.count, this.trailing});
  final String text;
  final int? count;
  final Widget? trailing;
  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final muted = theme.textTheme.bodySmall?.copyWith(
      color: theme.colorScheme.onSurfaceVariant,
    );
    // Large text: the title on its own line, the total under it (side by
    // side both would be cut to a few letters).
    if (MediaQuery.textScalerOf(context).scale(1) > 1.3) {
      return Padding(
        padding: const EdgeInsets.fromLTRB(16, 24, 16, 4),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            _Title(text, count: count, maxLines: 2),
            if (trailing != null)
              DefaultTextStyle.merge(style: muted, child: trailing!),
          ],
        ),
      );
    }
    return Padding(
      padding: const EdgeInsets.fromLTRB(16, 24, 16, 4),
      child: LayoutBuilder(
        builder: (context, box) => Row(
          children: [
            // The title and the total take what they need (capped, so they
            // always fit); the rule fills the rest between them.
            ConstrainedBox(
              constraints: BoxConstraints(maxWidth: box.maxWidth * 0.55),
              child: _Title(text, count: count),
            ),
            const SizedBox(width: 12),
            const Expanded(child: Divider(height: 1)),
            if (trailing != null) ...[
              const SizedBox(width: 12),
              ConstrainedBox(
                constraints: BoxConstraints(maxWidth: box.maxWidth * 0.35),
                child: DefaultTextStyle.merge(
                  style: muted,
                  maxLines: 1,
                  overflow: TextOverflow.ellipsis,
                  child: trailing!,
                ),
              ),
            ],
          ],
        ),
      ),
    );
  }
}

/// "Preparing  2": the title in semibold, its count quiet beside it.
class _Title extends StatelessWidget {
  const _Title(this.text, {this.count, this.maxLines = 1});
  final String text;
  final int? count;
  final int maxLines;
  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final style = theme.textTheme.titleMedium?.copyWith(
      fontWeight: FontWeight.w600,
    );
    return Semantics(
      header: true,
      child: Row(
        mainAxisSize: MainAxisSize.min,
        crossAxisAlignment: CrossAxisAlignment.baseline,
        textBaseline: TextBaseline.alphabetic,
        children: [
          Flexible(
            child: Text(
              text,
              maxLines: maxLines,
              overflow: TextOverflow.ellipsis,
              style: style,
            ),
          ),
          if (count != null) ...[
            const SizedBox(width: 6),
            Text(
              '$count',
              style: style?.copyWith(
                fontWeight: FontWeight.w400,
                color: theme.colorScheme.onSurfaceVariant,
                fontFeatures: const [FontFeature.tabularFigures()],
              ),
            ),
          ],
        ],
      ),
    );
  }
}

/// What the computer is making right now, one step off the page (the
/// desktop Queue's banner): a title and its rows, no rule.
class _Card extends StatelessWidget {
  const _Card({
    required this.title,
    required this.count,
    required this.children,
    this.note,
  });
  final String title;
  final int count;
  final Widget? note;
  final List<Widget> children;
  @override
  Widget build(BuildContext context) {
    final cs = Theme.of(context).colorScheme;
    return Padding(
      key: const Key('preparing-card'),
      padding: const EdgeInsets.fromLTRB(8, 16, 8, 0),
      child: Material(
        color: cs.surfaceContainer,
        borderRadius: BorderRadius.circular(Radii.xl),
        clipBehavior: Clip.antiAlias,
        child: Padding(
          padding: const EdgeInsets.symmetric(vertical: 6),
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.stretch,
            children: [
              Padding(
                padding: const EdgeInsets.fromLTRB(8, 8, 8, 4),
                child: _Title(title, count: count),
              ),
              ?note,
              // The card's 8 plus the rows' 8 puts covers and titles where
              // the rows outside it have them.
              for (final c in children) _InCard(child: c),
            ],
          ),
        ),
      ),
    );
  }
}

/// Marks rows inside a [_Card] (they use a smaller side inset).
class _InCard extends InheritedWidget {
  const _InCard({required super.child});
  static bool of(BuildContext context) =>
      context.dependOnInheritedWidgetOfExactType<_InCard>() != null;
  @override
  bool updateShouldNotify(_InCard old) => false;
}

/// One row, the same grid in every section (the desktop Queue's): a 40px
/// cover, the title over one quiet line, then on the right a thin bar with
/// its percentage or the place in line, then the row's menu or action.
class _Row extends StatelessWidget {
  const _Row({
    super.key,
    required this.docId,
    required this.title,
    this.author,
    this.meta,
    this.metaKey,
    this.bar,
    this.place,
    this.lines = const [],
    this.trailing,
    this.onTap,
    this.onLongPress,
  });
  final String docId;
  final String title;
  final String? author;

  /// After the author on the quiet line ("8 min left", "62% prepared").
  final String? meta;
  final Key? metaKey;

  /// The bar on the right: a value, or [_indeterminate]; null for none.
  final double? bar;

  /// "#2": the place in the computer's line, on the right.
  final String? place;

  /// Anything more under the quiet line (details, errors, buttons).
  final List<Widget> lines;
  final Widget? trailing;
  final VoidCallback? onTap;
  final VoidCallback? onLongPress;

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final muted = theme.textTheme.bodySmall?.copyWith(
      color: theme.colorScheme.onSurfaceVariant,
      fontFeatures: const [FontFeature.tabularFigures()],
    );
    final a = author;
    final quiet = [if (a != null && a.isNotEmpty) a, ?meta].join(' · ');
    final b = bar;
    final inset = _InCard.of(context) ? 8.0 : 16.0;
    return InkWell(
      onTap: onTap,
      onLongPress: onLongPress,
      child: ConstrainedBox(
        constraints: const BoxConstraints(minHeight: 76),
        child: Padding(
          padding: EdgeInsets.fromLTRB(
            inset,
            8,
            trailing == null ? inset : 4,
            8,
          ),
          child: Row(
            children: [
              CoverImage.id(docId, width: 40, height: 60, title: title),
              const SizedBox(width: 14),
              Expanded(
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  mainAxisSize: MainAxisSize.min,
                  children: [
                    Text(
                      title,
                      maxLines: 2,
                      overflow: TextOverflow.ellipsis,
                      style: theme.textTheme.titleSmall?.copyWith(
                        fontWeight: FontWeight.w600,
                      ),
                    ),
                    if (quiet.isNotEmpty) ...[
                      const SizedBox(height: 2),
                      // Wraps: the status ("Waiting for your computer to
                      // be in reach") must stay readable at any size.
                      Text(
                        quiet,
                        key: metaKey,
                        maxLines: 3,
                        overflow: TextOverflow.ellipsis,
                        style: muted,
                      ),
                    ],
                    if (lines.isNotEmpty) const SizedBox(height: 2),
                    for (final l in lines)
                      DefaultTextStyle.merge(style: muted, child: l),
                  ],
                ),
              ),
              if (b != null) ...[const SizedBox(width: 12), _BarPct(b)],
              if (place != null) ...[
                const SizedBox(width: 12),
                Text(place!, style: muted),
              ],
              if (trailing != null) ...[const SizedBox(width: 4), trailing!],
            ],
          ),
        ),
      ),
    );
  }
}

/// The desktop's thin bar with its percentage beside it.
class _BarPct extends StatelessWidget {
  const _BarPct(this.value);
  final double value;
  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final known = value != _indeterminate;
    return Row(
      mainAxisSize: MainAxisSize.min,
      children: [
        SizedBox(
          width: 56,
          child: LinearProgressIndicator(
            value: known ? value : null,
            minHeight: 3,
            borderRadius: BorderRadius.circular(Radii.xs),
          ),
        ),
        if (known) ...[
          const SizedBox(width: 8),
          SizedBox(
            width: 34,
            child: Text(
              '${(value.clamp(0.0, 1.0) * 100).floor()}%',
              textAlign: TextAlign.right,
              style: theme.textTheme.bodySmall?.copyWith(
                color: theme.colorScheme.onSurfaceVariant,
                fontFeatures: const [FontFeature.tabularFigures()],
              ),
            ),
          ),
        ],
      ],
    );
  }
}

/// [_Row.bar] value for a bar that is moving without a known amount.
const _indeterminate = -1.0;

/// The computer's side in a few words, for a row's quiet line: "about
/// 8 min left", "62% prepared", "Waiting".
String queueItemMeta(DesktopQueueItem i, DesktopQueue q) {
  if (i.isFailed) return 'Some of it could not be prepared';
  if (q.paused) return 'On hold';
  if (i.isGenerating) {
    final eta = i.etaS;
    return eta != null && eta > 0
        ? timeLeftText(Duration(seconds: eta.round()))
        : 'Preparing';
  }
  if (q.downloadsPaused) return 'Paused on your computer';
  return i.ready > 0 ? '${(i.fraction * 100).floor()}% prepared' : 'Waiting';
}

/// Why nothing in the section is moving, when the computer holds it back.
class _QueueHeldNote extends StatelessWidget {
  const _QueueHeldNote(this.q);
  final DesktopQueue q;
  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final muted = theme.colorScheme.onSurfaceVariant;
    return Padding(
      key: const Key('queue-held'),
      padding: const EdgeInsets.fromLTRB(16, 4, 16, 4),
      child: Row(
        children: [
          Icon(Icons.pause_circle_outline_rounded, size: 16, color: muted),
          const SizedBox(width: 8),
          Expanded(
            child: Text(
              q.paused
                  ? 'Your computer has paused preparing: another app needs the graphics card.'
                  : 'Preparing is paused in Kotoba on your computer (Queue).',
              style: theme.textTheme.bodySmall?.copyWith(color: muted),
            ),
          ),
        ],
      ),
    );
  }
}

/// A book in the computer's queue that this phone is not downloading.
class _QueueRow extends StatelessWidget {
  const _QueueRow(this.i, {required this.queue, this.author});
  final DesktopQueueItem i;
  final DesktopQueue queue;
  final String? author;
  @override
  Widget build(BuildContext context) => _Row(
    key: Key('queue-${i.docId}'),
    docId: i.docId,
    title: i.title,
    author: author,
    meta: queueItemMeta(i, queue),
    metaKey: Key('queue-text-${i.docId}'),
    bar: i.isGenerating ? i.fraction : null,
    place: i.isGenerating ? null : '#${i.position + 1}',
    // Not on this phone: a tap starts saving it here (the row then turns
    // into the book's download, its circle filling as parts arrive).
    trailing: _DownloadCircle(
      key: Key('download-${i.docId}'),
      tooltip: 'Download "${i.title}" to this phone',
      icon: Icons.arrow_downward_rounded,
      onPressed: () => Deps.of(context).downloads.startBook(
        DocSummary(
          id: i.docId,
          title: i.title,
          filename: '',
          format: '',
          status: 'ready',
          hasCover: false,
        ),
      ),
    ),
  );
}

/// Netflix-style download button: a ↓ in a circle before the download, then
/// a ring filling with how much is on the phone (pause in the middle; a ↓
/// again while paused). [value] null draws the plain circle; [_indeterminate]
/// a spinning ring (the size isn't known yet).
class _DownloadCircle extends StatelessWidget {
  const _DownloadCircle({
    super.key,
    required this.tooltip,
    required this.icon,
    required this.onPressed,
    this.value,
  });
  final String tooltip;
  final IconData icon;
  final VoidCallback onPressed;
  final double? value;

  @override
  Widget build(BuildContext context) {
    final cs = Theme.of(context).colorScheme;
    final v = value;
    final known = v != null && v != _indeterminate;
    return Semantics(
      value: known
          ? '${(v.clamp(0.0, 1.0) * 100).floor()}% on this phone'
          : null,
      child: IconButton(
        tooltip: tooltip,
        onPressed: onPressed,
        icon: SizedBox.square(
          dimension: 30,
          child: Stack(
            alignment: Alignment.center,
            children: [
              if (v == null)
                DecoratedBox(
                  decoration: BoxDecoration(
                    shape: BoxShape.circle,
                    border: Border.all(color: cs.onSurfaceVariant, width: 1.5),
                  ),
                  child: const SizedBox.expand(),
                )
              else
                SizedBox.expand(
                  child: CircularProgressIndicator(
                    value: known ? v.clamp(0.0, 1.0) : null,
                    strokeWidth: 2.5,
                    color: cs.primary,
                    backgroundColor: inactiveTrack(cs),
                  ),
                ),
              Icon(icon, size: 16),
            ],
          ),
        ),
      ),
    );
  }
}

/// An audiobook file (M4B / MP3) the computer is making for this phone.
class _ExportRow extends StatelessWidget {
  const _ExportRow(this.e, {this.author});
  final TrackedExport e;
  final String? author;

  @override
  Widget build(BuildContext context) {
    final deps = Deps.of(context);
    final tracker = deps.tracker;
    final active = deps.downloads.active[e.jobId];
    double? bar;
    String? meta = [?e.chapters, formatLabel(e.format)].join(' · ');
    final lines = <Widget>[];
    Widget? trailing;
    if (e.isFailed) {
      lines
        ..add(FailedExport(friendlyExportError(e.message)))
        ..add(
          _RowActions([
            TextButton(
              onPressed: () => tracker.dismiss(e.jobId),
              child: const Text('Dismiss'),
            ),
            FilledButton.tonal(
              onPressed: () => tracker.retry(e.jobId),
              child: const Text('Retry'),
            ),
          ]),
        );
    } else if (e.isDone) {
      final failed = active?.status == ActiveStatus.failed;
      if (!failed) bar = _indeterminate;
      if (failed) {
        lines
          ..add(
            FailedExport(
              FriendlyError(
                'Ready, but the download to this phone stopped. Tap Retry '
                'to continue from where it stopped.',
                active!.errorDetails ?? active.error,
              ),
            ),
          )
          ..add(
            _RowActions([
              FilledButton.tonal(
                onPressed: () => tracker.retryDownload(e.jobId),
                child: const Text('Retry'),
              ),
            ]),
          );
      } else {
        meta = '$meta · ready, downloading to this phone';
        trailing = IconButton(
          tooltip: 'Cancel download',
          icon: const Icon(Icons.close_rounded),
          onPressed: () => tracker.cancelDownload(e.jobId),
        );
      }
    } else {
      final f = e.fraction;
      bar = f > 0 ? f : _indeterminate;
      lines.add(
        Text(
          exportProgressText(stage: e.stage, message: e.message, fraction: f),
          maxLines: 1,
          overflow: TextOverflow.ellipsis,
        ),
      );
      trailing = IconButton(
        tooltip: 'Stop preparing',
        icon: const Icon(Icons.close_rounded),
        onPressed: () async {
          if (await confirmStopExport(
            context,
            message: e.message,
            stage: e.stage,
            fraction: e.fraction,
          )) {
            await tracker.cancel(e.jobId);
          }
        },
      );
    }
    return _Row(
      key: Key('export-${e.jobId}'),
      docId: e.docId,
      title: e.title,
      author: author,
      meta: meta,
      bar: bar,
      lines: lines,
      trailing: trailing,
    );
  }
}

/// An audiobook file coming to the phone.
class _TransferRow extends StatelessWidget {
  const _TransferRow(this.a);
  final ActiveDownload a;
  @override
  Widget build(BuildContext context) {
    final dm = Deps.of(context).downloads;
    // Its bytes come in ticks; only this row follows them.
    return ListenableBuilder(
      listenable: dm,
      builder: (context, _) => _row(context),
    );
  }

  Widget _row(BuildContext context) {
    final deps = Deps.of(context);
    final dm = deps.downloads;
    final failed = a.status == ActiveStatus.failed;
    final f = a.fraction;
    return _Row(
      key: Key('transfer-${a.exportId}'),
      docId: a.docId,
      title: a.docTitle,
      meta: failed
          ? a.chapters
          : [?a.chapters, 'Downloading to this phone'].join(' · '),
      bar: failed ? null : (f ?? _indeterminate),
      lines: [
        if (failed) ...[
          FailedExport(
            FriendlyError(
              a.error ?? DownloadManager.downloadStoppedText,
              a.errorDetails,
            ),
          ),
          _RowActions([
            TextButton(
              onPressed: () => dm.dismissFailed(a.exportId),
              child: const Text('Dismiss'),
            ),
            FilledButton.tonal(
              key: Key('transfer-retry-${a.exportId}'),
              onPressed: () => dm.retry(a.exportId),
              child: const Text('Retry'),
            ),
          ]),
        ],
      ],
      trailing: failed
          ? null
          : IconButton(
              tooltip: 'Cancel download',
              icon: const Icon(Icons.close_rounded),
              onPressed: () => deps.tracker.cancelDownload(a.exportId),
            ),
    );
  }
}

/// A row's buttons, under its text (they wrap rather than squeeze it).
class _RowActions extends StatelessWidget {
  const _RowActions(this.children);
  final List<Widget> children;
  @override
  Widget build(BuildContext context) => Padding(
    padding: const EdgeInsets.only(top: 4),
    child: OverflowBar(
      alignment: MainAxisAlignment.end,
      spacing: 8,
      overflowAlignment: OverflowBarAlignment.end,
      children: children,
    ),
  );
}

/// One book on this phone: its audiobook files and/or its parts saved chunk
/// by chunk (once the whole book is there). A file with only some of its
/// chapters ([chapters]) is an entry of its own.
class _Entry {
  _Entry(this.docId, this.title, {this.chapters});
  final String docId;
  final String title;
  final String? chapters;
  final List<Download> files = [];

  int get bytes =>
      files.fold<int>(0, (n, d) => n + d.sizeBytes) +
      (parts?.bytesOnPhone ?? 0);
  BookDownloader? parts;
}

/// Books fully saved on the phone, files of the same book (e.g. the
/// audiobook and the MP3) together.
/// [entries] with each book's files next to each other, books in the order
/// they first come.
List<_Entry> _byBook(List<_Entry> entries) {
  final order = <String, List<_Entry>>{};
  for (final e in entries) {
    (order[e.docId] ??= []).add(e);
  }
  // The whole book first, its chapter files under it.
  return [
    for (final l in order.values) ...[
      ...l.where((e) => e.chapters == null),
      ...l.where((e) => e.chapters != null),
    ],
  ];
}

List<_Entry> _entries(DownloadManager dm) {
  final byDoc = <String, _Entry>{};
  for (final d in dm.downloads) {
    if (!d.isWhole) {
      byDoc[d.exportId] = _Entry(d.docId, d.docTitle, chapters: d.chapters)
        ..files.add(d);
      continue;
    }
    byDoc.putIfAbsent(d.docId, () => _Entry(d.docId, d.docTitle)).files.add(d);
  }
  for (final b in dm.books.values) {
    if (!b.isComplete && !dm.sentAll(b.docId)) continue;
    byDoc.putIfAbsent(b.docId, () => _Entry(b.docId, b.title)).parts = b;
  }
  return byDoc.values.toList();
}

/// A book being saved part by part. Under "Downloading" the bar is the
/// phone's copy; under "Preparing on your computer" the bar is the
/// computer's progress. Either way, while the book is in the computer's
/// [queue] its line ("Preparing · 56% · about 14 min left") shows too.
class _PartsRow extends StatelessWidget {
  const _PartsRow(this.b, {this.author, this.queue});
  final BookDownloader b;
  final String? author;
  final DesktopQueue? queue;

  @override
  Widget build(BuildContext context) {
    final dm = Deps.of(context).downloads;
    return ListenableBuilder(
      listenable: b,
      builder: (context, _) {
        final p = b.shown;
        final paused = b.status == BookDownloadStatus.paused;
        final status = switch (b.status) {
          BookDownloadStatus.paused => 'Paused',
          BookDownloadStatus.queued => queuedText(
            dm.transferSlots.placeInLine(b),
            DownloadManager.maxDownloading,
          ),
          BookDownloadStatus.offline =>
            'Waiting for your computer to be in reach',
          BookDownloadStatus.storageFull => storageFullText,
          BookDownloadStatus.starting => 'Starting…',
          BookDownloadStatus.settingUp => 'Setting up on this phone…',
          _ => null,
        };
        final q = queue;
        final item = q?.itemFor(b.docId);
        final preparing = b.status == BookDownloadStatus.waiting;
        // Waiting on the computer: its side on the quiet line, and its bar
        // (making it now) or the place in line. Otherwise the phone's copy.
        final inLine = preparing && item != null && !item.isGenerating;
        final meta = preparing
            ? (item != null && q != null
                  ? queueItemMeta(item, q)
                  : 'Waiting for your computer')
            : status ??
                  (b.replacing
                      ? 'Downloading the new voice'
                      : 'Downloading to this phone');
        // The bar is the computer's progress while it makes this book; the
        // phone's copy is the ring.
        final bar = preparing && item != null && item.isGenerating
            ? item.fraction
            : null;
        return _Row(
          key: Key('parts-${b.docId}'),
          docId: b.docId,
          title: b.title,
          author: author,
          meta: meta,
          metaKey: Key('parts-computer-${b.docId}'),
          bar: bar,
          place: inLine ? '#${item.position + 1}' : null,
          onTap: b.hasPlayable ? () => _play(context) : null,
          lines: [
            // The phone's copy: how much is saved, its size, how far the
            // computer is, the speed.
            if (p.total > 0)
              Text(
                chunkProgressText(
                  p,
                  lastKnown: b.status == BookDownloadStatus.offline,
                ),
                key: Key('parts-text-${b.docId}'),
                maxLines: 2,
                overflow: TextOverflow.ellipsis,
              ),
            if (b.replacing)
              Text(
                b.replacementFailed ? newVoiceFailedHint : newVoiceHint,
                key: Key('parts-voice-${b.docId}'),
              ),
          ],
          // The ring, then one menu for the rest (so the text keeps its
          // width); a tap on the row plays what is saved.
          trailing: Row(
            mainAxisSize: MainAxisSize.min,
            children: [
              _DownloadCircle(
                key: Key('ring-${b.docId}'),
                tooltip: paused
                    ? 'Resume download'
                    : b.status == BookDownloadStatus.offline
                    ? 'Pause download (now waiting for your computer)'
                    : 'Pause download',
                icon: paused
                    ? Icons.arrow_downward_rounded
                    : Icons.pause_rounded,
                value: p.total == 0 ? _indeterminate : p.fraction,
                onPressed: () =>
                    paused ? dm.resumeBook(b.docId) : dm.pauseBook(b.docId),
              ),
              PopupMenuButton<String>(
                key: Key('more-parts-${b.docId}'),
                tooltip: 'Options for "${b.title}"',
                icon: const Icon(Icons.more_vert_rounded),
                onSelected: (v) {
                  switch (v) {
                    case 'play':
                      _play(context);
                    case 'delete':
                      _confirmDeleteParts(context, dm, b);
                  }
                },
                itemBuilder: (_) => [
                  if (b.hasPlayable)
                    PopupMenuItem(
                      key: Key('play-parts-${b.docId}'),
                      value: 'play',
                      child: const Text('Play what is saved'),
                    ),
                  PopupMenuItem(
                    key: Key('delete-parts-${b.docId}'),
                    value: 'delete',
                    child: const Text('Delete from this phone'),
                  ),
                ],
              ),
            ],
          ),
        );
      },
    );
  }

  void _play(BuildContext context) => openSavedParts(
    context,
    b.doc ??
        DocSummary(
          id: b.docId,
          title: b.title,
          filename: '',
          format: '',
          status: 'ready',
          hasCover: false,
        ),
  );
}

Future<void> _confirmDeleteParts(
  BuildContext context,
  DownloadManager dm,
  BookDownloader b,
) async {
  final ok = await showConfirmDialog(
    context,
    title: 'Delete from this phone?',
    message:
        '"${b.title}" (${sizeText(b.bytesOnPhone)}) will be removed from this phone. It stays on your computer.',
    confirmLabel: 'Delete',
  );
  if (ok == true) await dm.deleteBook(b.docId);
}

/// One downloaded book, like a downloads list in a video app: cover (with
/// how far you are along its bottom edge), title, author, one line with the
/// time left and the size. Tap opens it in the player; the check button
/// (or a long press) offers Play and Delete.
class _BookTile extends StatelessWidget {
  const _BookTile(this.entry, {this.desktopDoc, this.part = false});
  final _Entry entry;

  /// Another file of the book in the row above: named by what it holds
  /// ("Chapters 2-3"), not by the book's title again.
  final bool part;

  /// The desktop's view of this book; null when unknown or not connected.
  final DocSummary? desktopDoc;

  List<Download> get files => entry.files;

  DocSummary get _doc =>
      entry.parts?.doc ??
      DocSummary(
        id: entry.docId,
        title: entry.title,
        filename: '',
        format: '',
        status: 'ready',
        hasCover: false,
      );

  /// What a tap plays: the audiobook file, else the book saved in parts.
  Download get _main => files.isEmpty
      ? streamDownloadFor(_doc)
      : files.firstWhere((d) => d.format == 'm4b', orElse: () => files.first);

  String _id(Download d) => d.isWhole ? d.docId : d.exportId;

  void _play(BuildContext context) => files.isEmpty
      ? openSavedParts(context, _doc, autoplay: false)
      : openPlayer(context, _main, autoplay: false);

  @override
  Widget build(BuildContext context) {
    final main = _main;
    final author = desktopDoc?.author;
    return ListeningState(
      download: main,
      doc: desktopDoc,
      manifest: entry.parts?.manifest,
      readManifest: entry.parts?.readManifest,
      voice: entry.parts?.doc?.voiceId,
      builder: (context, ms, map) {
        final total = map?.timeline.durationMs ?? 0;
        final d = desktopDoc;
        // Same words as the library: a book the desktop says is finished is
        // Finished here too.
        final finished = entry.chapters == null && d != null && isFinished(d);
        final started = !finished && ms != null && ms > 0;
        final time = finished
            ? 'Finished'
            : started && total > 0
            ? '${hoursMinutes(total - ms)} left'
            : total > 0
            ? hoursMinutes(total)
            : null;
        return _Row(
          key: Key('book-${_id(main)}'),
          docId: main.docId,
          title: part ? entry.chapters ?? 'Whole book' : entry.title,
          author: part ? null : author,
          meta: [
            if (!part) ?entry.chapters,
            ?time,
            if (entry.parts case final p? when files.isEmpty && !p.isComplete)
              p.shown.saved == 0
                  ? 'Text only, for the phone voice'
                  : 'Audio ${(p.shown.fraction * 100).floor()}%',
            formatBytes(entry.bytes),
          ].join(' · '),
          metaKey: const Key('left-off-subtitle'),
          onTap: () => _play(context),
          onLongPress: () => _showActions(context),
          trailing: IconButton(
            key: Key('more-${_id(main)}'),
            tooltip: 'Options for "${entry.title}"',
            icon: const Icon(Icons.more_vert_rounded),
            onPressed: () => _showActions(context),
          ),
        );
      },
    );
  }

  Future<void> _showActions(BuildContext context) async {
    final dm = Deps.of(context).downloads;
    final parts = entry.parts;
    final count = files.length + (parts == null ? 0 : 1);
    final pick = await showSheet<Object>(
      context,
      isScrollControlled: false,
      builder: (ctx) => Column(
        mainAxisSize: MainAxisSize.min,
        children: [
          Padding(
            padding: const EdgeInsets.fromLTRB(16, 0, 16, 8),
            child: Align(
              alignment: Alignment.centerLeft,
              child: Text(
                [entry.title, ?entry.chapters].join(', '),
                maxLines: 2,
                overflow: TextOverflow.ellipsis,
                style: Theme.of(ctx).textTheme.titleSmall,
              ),
            ),
          ),
          ListTile(
            key: const Key('sheet-play'),
            leading: const Icon(Icons.play_arrow_rounded),
            title: const Text('Play'),
            onTap: () => Navigator.pop(ctx, 'play'),
          ),
          for (final d in files)
            ListTile(
              key: Key('delete-${d.format}'),
              leading: Icon(
                Icons.delete_outline_rounded,
                color: Theme.of(ctx).colorScheme.error,
              ),
              title: Text(
                count == 1
                    ? 'Delete download'
                    : 'Delete ${formatShort(d.format)} file',
                style: TextStyle(color: Theme.of(ctx).colorScheme.error),
              ),
              subtitle: Text(formatBytes(d.sizeBytes)),
              onTap: () => Navigator.pop(ctx, d),
            ),
          if (parts != null)
            ListTile(
              key: const Key('delete-parts'),
              leading: Icon(
                Icons.delete_outline_rounded,
                color: Theme.of(ctx).colorScheme.error,
              ),
              title: Text(
                'Delete download',
                style: TextStyle(color: Theme.of(ctx).colorScheme.error),
              ),
              subtitle: Text(formatBytes(parts.bytesOnPhone)),
              onTap: () => Navigator.pop(ctx, parts),
            ),
        ],
      ),
    );
    if (!context.mounted) return;
    if (pick == 'play') {
      _play(context);
    } else if (pick is Download) {
      await _confirmDelete(context, dm, pick);
    } else if (pick is BookDownloader) {
      await _confirmDeleteParts(context, dm, pick);
    }
  }

  Future<void> _confirmDelete(
    BuildContext context,
    DownloadManager dm,
    Download d,
  ) async {
    final ok = await showConfirmDialog(
      context,
      title: 'Delete from this phone?',
      message:
          '"${d.docTitle}" (${[?d.chapters, formatShort(d.format), formatBytes(d.sizeBytes)].join(', ')}) will be removed from this phone. It stays on your computer.',
      confirmLabel: 'Delete',
    );
    if (ok == true) await dm.delete(d);
  }
}
