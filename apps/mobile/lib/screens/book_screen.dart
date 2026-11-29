import 'dart:async';

import 'package:flutter/material.dart';

import '../app.dart';
import '../player/left_off_text.dart';
import '../player/player_controller.dart' show PlayerController;
import '../player/player_entry.dart';
import '../logic/history.dart';
import '../logic/download_text.dart';
import '../logic/labels.dart';
import '../player/logic/timeline_map.dart' show formatHms, TimelineMap;
import '../player/mini_player.dart';
import '../protocol/friendly_error.dart';
import '../protocol/models.dart';
import '../state/chunk_downloader.dart';
import '../state/download_manager.dart';
import '../state/export_tracker.dart';
import '../widgets/confirm_stop.dart';
import '../widgets/export_error.dart';
import 'home_shell.dart' show homeTab, kDownloadsTab;
import '../storage/chunk_store.dart' show BookManifest;
import '../storage/download.dart';
import '../widgets/cover.dart';
import '../widgets/error_state.dart';
import '../widgets/skeleton.dart';
import 'bookmarks_section.dart';

String formatBytes(int? b) {
  if (b == null) return '';
  const u = ['B', 'KB', 'MB', 'GB'];
  var v = b.toDouble();
  var i = 0;
  while (v >= 1024 && i < u.length - 1) {
    v /= 1024;
    i++;
  }
  return '${v.toStringAsFixed(i == 0 ? 0 : 1)} ${u[i]}';
}

class BookScreen extends StatefulWidget {
  const BookScreen({super.key, required this.doc});
  final DocSummary doc;
  @override
  State<BookScreen> createState() => _BookScreenState();
}

class _BookScreenState extends State<BookScreen> {
  List<ExportItem>? _exports;
  String? _error;
  bool _creating = false;
  // Fresh copy of the doc (reading progress) -- the list's copy can be stale.
  DocSummary? _freshDoc;
  // How much of the book the desktop has synthesized (null = unknown).
  SynthesisProgress? _synth;
  bool _opening = false;

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addPostFrameCallback((_) {
      if (!mounted) return;
      _refresh();
      // Bookmarks made on the desktop since the last pull.
      final repo = Deps.maybeOf(context)?.player?.bookmarks;
      if (repo != null) unawaited(repo.sync());
    });
    // Keep "N% ready on your computer" and the export list current while the
    // screen is open (cheap: three small requests every few seconds).
    _poll = Timer.periodic(const Duration(seconds: 6), (_) {
      if (mounted && !_opening) _refresh();
    });
  }

  Timer? _poll;

  @override
  void dispose() {
    _poll?.cancel();
    _tracker?.removeListener(_onTracker);
    super.dispose();
  }

  Future<void> _refresh() async {
    final app = Deps.of(context).app;
    final api = app.api;
    if (api == null) return;
    try {
      try {
        final d = await api.getDoc(widget.doc.id);
        if (mounted) setState(() => _freshDoc = d);
      } catch (_) {}
      try {
        final p = await api.synthesisProgress(widget.doc.id);
        if (mounted) setState(() => _synth = p);
      } catch (_) {}
      final list = await api.listExports(widget.doc.id);
      if (!mounted) return;
      setState(() {
        _exports = list;
        _error = null;
      });
    } catch (e) {
      app.noteTransportError(e);
      if (mounted) {
        setState(
          () => _error = e is ApiException
              ? 'Your computer returned an error (${e.status})'
              : "Can't reach your computer",
        );
      }
    }
  }

  Future<void> _create(String format) async {
    final deps = Deps.of(context);
    final app = deps.app;
    final api = app.api;
    if (api == null) return;
    final messenger = ScaffoldMessenger.of(context);
    final nav = Navigator.of(context);
    final doc = _freshDoc ?? widget.doc;
    setState(() => _creating = true);
    try {
      final id = await api.startExport(doc.id, format);
      deps.tracker.add(
        TrackedExport(
          jobId: id,
          docId: doc.id,
          title: doc.title,
          format: format,
          startedAt: DateTime.now(),
        ),
      );
      messenger.hideCurrentSnackBar();
      messenger.showSnackBar(
        SnackBar(
          content: const Text(
            'Preparing your audiobook — follow it in Downloads',
          ),
          action: SnackBarAction(
            label: 'View',
            onPressed: () {
              nav.popUntil((r) => r.isFirst);
              homeTab.value = kDownloadsTab;
            },
          ),
        ),
      );
      unawaited(_refresh());
    } catch (e) {
      app.noteTransportError(e);
      messenger.showSnackBar(
        SnackBar(
          content: Text(
            e is ApiException
                ? 'Could not start preparing the audiobook (${e.status})'
                : 'Could not start preparing the audiobook',
          ),
        ),
      );
    } finally {
      if (mounted) setState(() => _creating = false);
    }
  }

  /// Refresh the export list when one of this doc's tracked exports changes
  /// state (e.g. finished), so the finished file appears without a pull.
  String _sig = '';
  void _onTracker() {
    final sig = [
      for (final e in _tracker!.forDoc(widget.doc.id)) '${e.jobId}:${e.status}',
    ].join(',');
    if (sig != _sig) {
      _sig = sig;
      if (mounted) _refresh();
    }
  }

  ExportTracker? _tracker;

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    final t = Deps.of(context).tracker;
    if (!identical(t, _tracker)) {
      _tracker?.removeListener(_onTracker);
      _tracker = t..addListener(_onTracker);
      _sig = [
        for (final e in t.forDoc(widget.doc.id)) '${e.jobId}:${e.status}',
      ].join(',');
    }
  }

  Future<void> _listenNow(DocSummary doc) async {
    final app = Deps.of(context).app;
    final messenger = ScaffoldMessenger.of(context);
    setState(() => _opening = true);
    try {
      await openStreamPlayer(context, doc);
      if (mounted) unawaited(_refresh());
    } catch (e) {
      app.noteTransportError(e);
      messenger.showSnackBar(
        const SnackBar(content: Text('Could not start streaming')),
      );
    } finally {
      if (mounted) setState(() => _opening = false);
    }
  }

  bool _inProgress(Deps deps, String fmt) =>
      (_exports ?? const <ExportItem>[]).any(
        (e) => e.isActive && (e.format ?? '') == fmt,
      ) ||
      deps.tracker
          .forDoc(widget.doc.id)
          .any((t) => t.isRunning && t.format == fmt);

  /// The audiobook being prepared on the computer for this book, if any.
  _Prep? _prep(Deps deps) {
    for (final t in deps.tracker.forDoc(widget.doc.id)) {
      if (t.isRunning) {
        return _Prep(t.jobId, t.format, t.fraction, t.stage, t.message);
      }
    }
    for (final e in _exports ?? const <ExportItem>[]) {
      if (e.isActive) {
        return _Prep(
          e.jobId,
          e.format ?? 'm4b',
          e.fraction,
          e.stage,
          e.message,
        );
      }
    }
    return null;
  }

  /// "Download for offline listening": saves the book on the phone part by
  /// part, as the computer synthesizes it (no audiobook file involved).
  Future<void> _getOffline(Deps deps, DocSummary doc) async {
    await deps.downloads.startBook(doc);
  }

  /// "Save as audiobook file": reuses a finished file on the computer when
  /// there is one, otherwise asks it to prepare one.
  Future<void> _getFile(Deps deps, DocSummary doc, String fmt) async {
    if (_inProgress(deps, fmt)) return;
    for (final e in _sortedExports()) {
      if (e.isDone && !e.removedFromComputer && (e.format ?? '') == fmt) {
        unawaited(deps.downloads.start(doc, e));
        return;
      }
    }
    await _create(fmt);
  }

  List<ExportItem> _sortedExports() {
    final l = [...?_exports];
    l.sort((a, b) => (b.createdAt ?? '').compareTo(a.createdAt ?? ''));
    return l;
  }

  Future<void> _chooseFormat(
    Deps deps,
    DocSummary doc,
    Set<String> have,
  ) async {
    final fmt = await showModalBottomSheet<String>(
      context: context,
      showDragHandle: true,
      builder: (ctx) => SafeArea(
        child: Column(
          mainAxisSize: MainAxisSize.min,
          children: [
            for (final f in const ['m4b', 'mp3'])
              if (!have.contains(f))
                ListTile(
                  key: Key('format-$f'),
                  leading: const Icon(Icons.audiotrack_rounded),
                  title: Text(
                    f == 'm4b'
                        ? 'Save as audiobook file (M4B, with chapters)'
                        : 'Save as MP3',
                  ),
                  subtitle: Text(
                    f == 'm4b'
                        ? 'One file for audiobook apps. Your computer prepares the whole book first.'
                        : 'One file for any music or audio app. Your computer prepares the whole book first.',
                  ),
                  onTap: () => Navigator.pop(ctx, f),
                ),
          ],
        ),
      ),
    );
    if (fmt != null && mounted) await _getFile(deps, doc, fmt);
  }

  Future<void> _stop(_Prep p) async {
    final ok = await confirmStopExport(
      context,
      message: p.message,
      stage: p.stage,
      fraction: p.fraction,
    );
    if (!ok || !mounted) return;
    await Deps.of(context).tracker.cancel(p.jobId);
    await _refresh();
  }

  Widget _offlineSection(Deps deps, DocSummary doc, List<Download> local) {
    final theme = Theme.of(context);
    final dm = deps.downloads;
    final prep = _prep(deps);
    final transfers = [
      for (final a in dm.active.values)
        if (a.docId == doc.id) a,
    ];
    final have = {for (final d in local) d.format};
    final sorted = _sortedExports();
    final newest = sorted.isEmpty ? null : sorted.first;
    final failed = prep == null && newest != null && newest.status == 'failed'
        ? newest
        : null;
    final children = <Widget>[];
    final book = dm.books[doc.id];
    if (book != null) children.add(_BookDownloadBlock(book: book, doc: doc));

    for (final d in local) {
      children.add(
        ListTile(
          key: Key('saved-${d.format}'),
          contentPadding: EdgeInsets.zero,
          leading: Icon(
            Icons.check_circle_rounded,
            color: theme.colorScheme.primary,
          ),
          title: const Text('Saved on this phone'),
          subtitle: Text(
            '${formatShort(d.format)} · ${formatBytes(d.sizeBytes)}',
          ),
        ),
      );
    }
    for (final a in transfers) {
      final failedDl = a.status == ActiveStatus.failed;
      children.add(
        ListTile(
          key: Key('downloading-${a.format}'),
          contentPadding: EdgeInsets.zero,
          title: Text(
            failedDl
                ? (a.error == DownloadManager.removedFromComputerText
                      ? a.error!
                      : 'Download failed. ${a.error ?? ''}'.trim())
                : 'Downloading to this phone…'
                      '${a.fraction == null ? '' : ' ${percentLabel(a.fraction!)}'}',
          ),
          subtitle: failedDl
              ? null
              : Padding(
                  padding: const EdgeInsets.only(top: 6),
                  child: LinearProgressIndicator(value: a.fraction),
                ),
          trailing: failedDl
              ? TextButton(
                  onPressed: () {
                    final e = sorted
                        .where((e) => e.jobId == a.exportId)
                        .firstOrNull;
                    if (e != null) dm.start(doc, e);
                  },
                  child: const Text('Retry'),
                )
              : TextButton(
                  onPressed: () => dm.cancel(a.exportId),
                  child: const Text('Cancel'),
                ),
        ),
      );
    }
    if (prep != null) {
      children.add(
        Column(
          key: const Key('preparing'),
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Text(
              prep.fraction > 0
                  ? 'Preparing on your computer… ${percentLabel(prep.fraction)}'
                  : 'Preparing on your computer…',
              style: theme.textTheme.bodyLarge,
            ),
            const SizedBox(height: 8),
            Row(
              children: [
                Expanded(
                  child: ClipRRect(
                    borderRadius: BorderRadius.circular(2),
                    child: LinearProgressIndicator(
                      value: prep.fraction > 0 ? prep.fraction : null,
                      minHeight: 4,
                    ),
                  ),
                ),
                const SizedBox(width: 8),
                TextButton(
                  key: const Key('stop-preparing'),
                  onPressed: () => _stop(prep),
                  child: const Text('Stop'),
                ),
              ],
            ),
            Text(
              'You can leave this screen; it keeps going. Follow it in Downloads.',
              style: theme.textTheme.bodySmall?.copyWith(
                color: theme.colorScheme.onSurfaceVariant,
              ),
            ),
          ],
        ),
      );
    }
    if (failed != null) {
      final fmt = failed.format ?? 'm4b';
      children.add(
        Column(
          key: const Key('last-attempt-failed'),
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            FailedExport(friendlyExportError(failed.message)),
            Align(
              alignment: Alignment.centerLeft,
              child: TextButton(
                key: const Key('retry-prepare'),
                onPressed: _creating ? null : () => _create(fmt),
                child: const Text('Try again'),
              ),
            ),
          ],
        ),
      );
    }
    final busy = prep != null || transfers.isNotEmpty;
    final connected = deps.app.isConnected;
    final canChoose = !busy && have.length < 2;
    final showDownload =
        book == null && local.isEmpty && failed == null && !busy;
    final chooseAction = _creating || _exports == null
        ? null
        : () => _chooseFormat(deps, doc, have);
    if (showDownload) {
      children.add(
        Row(
          children: [
            Expanded(
              child: OutlinedButton.icon(
                key: const Key('download-offline'),
                style: OutlinedButton.styleFrom(
                  minimumSize: const Size.fromHeight(48),
                ),
                onPressed: connected ? () => _getOffline(deps, doc) : null,
                icon: const Icon(Icons.download_rounded),
                label: const Text('Download for offline listening'),
              ),
            ),
            if (canChoose) ...[
              const SizedBox(width: 8),
              IconButton(
                key: const Key('other-format'),
                tooltip: 'Other formats',
                icon: const Icon(Icons.more_vert_rounded),
                onPressed: chooseAction,
              ),
            ],
          ],
        ),
      );
    } else if (canChoose) {
      children.add(
        Align(
          alignment: Alignment.centerLeft,
          child: TextButton(
            key: const Key('other-format'),
            style: TextButton.styleFrom(
              padding: EdgeInsets.zero,
              tapTargetSize: MaterialTapTargetSize.padded,
            ),
            onPressed: chooseAction,
            child: Text(
              local.isEmpty && book == null
                  ? 'Other format'
                  : 'Download another format',
            ),
          ),
        ),
      );
    }
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: children,
    );
  }

  /// The live controller when this book is the one loaded in the player.
  PlayerController? _liveFor(Deps deps, DocSummary doc) {
    final c = deps.player?.current;
    return c != null && c.download.docId == doc.id ? c : null;
  }

  /// Pause / Resume (and a way into the full player) for the book that is
  /// loaded in the player right now.
  Widget _nowPlaying(PlayerController c) {
    return ListenableBuilder(
      listenable: c,
      builder: (context, _) => Row(
        children: [
          Expanded(
            child: FilledButton.icon(
              key: const Key('toggle-play'),
              style: FilledButton.styleFrom(
                minimumSize: const Size.fromHeight(56),
              ),
              onPressed: c.togglePlay,
              icon: Icon(
                c.playing ? Icons.pause_rounded : Icons.play_arrow_rounded,
              ),
              label: Text(c.playing ? 'Pause' : 'Resume'),
            ),
          ),
          const SizedBox(width: 8),
          IconButton.filledTonal(
            key: const Key('open-player'),
            tooltip: 'Open player',
            onPressed: () => showPlayer(context, c),
            icon: const Icon(Icons.open_in_full_rounded),
          ),
        ],
      ),
    );
  }

  Widget _hero(Deps deps, DocSummary doc, Download? local) {
    final live = _liveFor(deps, doc);
    if (live != null) return _nowPlaying(live);
    if (local != null) {
      return FilledButton.icon(
        key: const Key('play-downloaded'),
        style: FilledButton.styleFrom(minimumSize: const Size.fromHeight(56)),
        onPressed: () => openPlayer(context, local),
        icon: const Icon(Icons.play_arrow_rounded),
        label: const Text('Play'),
      );
    }
    if (!doc.isReady || deps.player == null) return const SizedBox.shrink();
    final connected = deps.app.isConnected;
    final saved = deps.downloads.books[doc.id];
    final theme = Theme.of(context);
    final caption = theme.textTheme.bodySmall?.copyWith(
      color: theme.colorScheme.onSurfaceVariant,
    );
    if (saved != null && saved.progress.saved > 0) {
      // Part of the book is on the phone: play it from there, streaming the
      // rest from the computer while it is reachable.
      return Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          FilledButton.icon(
            key: const Key('play-saved-parts'),
            style: FilledButton.styleFrom(
              minimumSize: const Size.fromHeight(56),
            ),
            onPressed: _opening ? null : () => _listenNow(doc),
            icon: const Icon(Icons.play_arrow_rounded),
            label: const Text('Play'),
          ),
          if (!saved.isComplete) ...[
            const SizedBox(height: 8),
            Text(
              connected
                  ? 'Plays what is saved and streams the rest.'
                  : 'Plays what is saved on this phone.',
              key: const Key('ready-text'),
              style: caption,
            ),
          ],
          const SizedBox(height: 4),
        ],
      );
    }
    final p = _synth;
    final partial = p != null && p.total > 0 && p.fraction < 1;
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        FilledButton.icon(
          key: const Key('listen-now'),
          style: FilledButton.styleFrom(minimumSize: const Size.fromHeight(56)),
          onPressed: connected && !_opening ? () => _listenNow(doc) : null,
          icon: _opening
              ? const SizedBox(
                  width: 18,
                  height: 18,
                  child: CircularProgressIndicator(strokeWidth: 2),
                )
              : const Icon(Icons.play_arrow_rounded),
          label: const Text('Listen now'),
        ),
        const SizedBox(height: 8),
        // Audio readiness is words, not a second bar: the one bar below is
        // the reading progress.
        Text(
          !connected
              ? 'Connect to your computer to listen, or download the book to listen offline.'
              : partial
              ? 'Audio ${(p.fraction * 100).clamp(1, 99).floor()}% ready \u2014 playback waits when it catches up.'
              : 'Streams from your computer.',
          key: const Key('ready-text'),
          style: caption,
        ),
        const SizedBox(height: 4),
      ],
    );
  }

  @override
  Widget build(BuildContext context) {
    final deps = Deps.of(context);
    final doc = _freshDoc ?? widget.doc;
    final theme = Theme.of(context);
    return Scaffold(
      appBar: AppBar(),
      bottomNavigationBar: const MiniPlayer(safeBottom: true),
      body: RefreshIndicator(
        onRefresh: _refresh,
        child: ListenableBuilder(
          listenable: Listenable.merge([
            deps.downloads,
            deps.tracker,
            deps.app,
            if (deps.player != null) deps.player!,
          ]),
          builder: (context, _) {
            final local =
                [
                  for (final d in deps.downloads.downloads)
                    if (d.docId == doc.id) d,
                ]..sort(
                  (a, b) =>
                      a.format == 'm4b' ? -1 : (b.format == 'm4b' ? 1 : 0),
                );
            final hero = local.isEmpty ? null : local.first;
            final parts = deps.downloads.books[doc.id];
            final progressFor =
                hero ??
                (parts != null && parts.progress.saved > 0
                    ? streamDownloadFor(doc)
                    : null);
            return ListView(
              physics: const AlwaysScrollableScrollPhysics(),
              padding: const EdgeInsets.fromLTRB(16, 0, 16, 24),
              children: [
                Center(
                  child: CoverImage(
                    doc,
                    width: 180,
                    height: 270,
                    natural: true,
                    shadow: true,
                  ),
                ),
                const SizedBox(height: 20),
                Text(
                  doc.title,
                  style: theme.textTheme.headlineSmall,
                  maxLines: 2,
                  overflow: TextOverflow.ellipsis,
                ),
                const SizedBox(height: 16),
                if (doc.isReady) ...[
                  _hero(deps, doc, hero),
                  const SizedBox(height: 16),
                  _ProgressBlock(
                    doc: doc,
                    download: progressFor,
                    manifest: parts?.manifest,
                    connected: deps.app.isConnected,
                  ),
                  const SizedBox(height: 20),
                  if (_error != null && _exports == null && local.isEmpty)
                    ErrorState(
                      key: const Key('book-error'),
                      icon: _error!.startsWith("Can't reach")
                          ? Icons.wifi_off_rounded
                          : Icons.error_outline_rounded,
                      title: _error!.startsWith("Can't reach")
                          ? "Can't reach Kotoba on your computer"
                          : _error!,
                      message:
                          'Make sure Kotoba is open and on the same Wi-Fi.',
                      onRetry: _refresh,
                    )
                  else ...[
                    if (_error != null)
                      ListTile(
                        contentPadding: EdgeInsets.zero,
                        leading: Icon(
                          Icons.error_outline_rounded,
                          color: theme.colorScheme.error,
                        ),
                        title: Text(_error!),
                        trailing: TextButton(
                          onPressed: _refresh,
                          child: const Text('Try again'),
                        ),
                      ),
                    if (_exports == null &&
                        _error == null &&
                        deps.app.api != null &&
                        local.isEmpty)
                      const _ActionsSkeleton()
                    else
                      _offlineSection(deps, doc, local),
                  ],
                  BookmarksSection(doc: doc),
                ] else
                  Text(
                    'This book is still being prepared on your computer. '
                    'You can listen once it is ready.',
                    style: theme.textTheme.bodyMedium,
                  ),
              ],
            );
          },
        ),
      ),
    );
  }
}

/// Placeholder for the download actions while the export list loads.
class _ActionsSkeleton extends StatelessWidget {
  const _ActionsSkeleton();
  @override
  Widget build(BuildContext context) => const Column(
    key: Key('book-skeleton'),
    crossAxisAlignment: CrossAxisAlignment.start,
    children: [
      Skeleton(height: 48, radius: 24),
      SizedBox(height: 12),
      SkeletonLine(width: 140, height: 14),
    ],
  );
}

class _Prep {
  const _Prep(this.jobId, this.format, this.fraction, this.stage, this.message);
  final String jobId;
  final String format;
  final double fraction;
  final String? stage;
  final String? message;
}

/// One plain line: "10% · Chapter 3 · 1:30:28 in". The desktop's reading
/// percentage and the phone's listening position are merged; the chapter is
/// what gets ellipsized, never the time.
class _ProgressBlock extends StatelessWidget {
  const _ProgressBlock({
    required this.doc,
    this.download,
    this.manifest,
    this.connected = false,
  });
  final DocSummary doc;
  final Download? download;
  final BookManifest? manifest;

  /// Whether the desktop's position is current enough to show: the player
  /// only consults it when connected, so the label does the same.
  final bool connected;

  @override
  Widget build(BuildContext context) {
    final fraction = isFinished(doc)
        ? 1.0
        : (doc.readingProgress ?? 0).clamp(0.0, 1.0);
    final hasPlayer = download != null && Deps.of(context).player != null;
    Widget line(int? ms, TimelineMap? map) {
      final listening = ms != null && ms > 0;
      final nowPlaying =
          Deps.of(context).player?.current?.download.docId == doc.id;
      final started = hasDesktopHistory(doc) || listening || nowPlaying;
      final chapter = listening ? map?.chapterTitleAt(ms) : null;
      final lead = hasDesktopHistory(doc)
          ? (listening || isFinished(doc) || (doc.readingProgress ?? 0) <= 0
                ? shortProgress(doc)
                : progressText(doc))
          : null;
      return Column(
        key: const Key('progress-block'),
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          ClipRRect(
            borderRadius: BorderRadius.circular(2),
            child: LinearProgressIndicator(value: fraction, minHeight: 4),
          ),
          const SizedBox(height: 8),
          started
              ? _JoinedLine(
                  key: const Key('progress-line'),
                  lead: lead ?? (listening ? null : 'Listening now'),
                  middle: chapter == null || chapter.isEmpty ? null : chapter,
                  tail: listening ? '${formatHms(ms)} in' : null,
                )
              : Text('Not started', key: const Key('progress-line')),
        ],
      );
    }

    return hasPlayer
        ? ListeningState(
            download: download!,
            doc: connected ? doc : null,
            manifest: manifest,
            builder: (context, ms, map) => line(ms, map),
          )
        : line(null, null);
  }
}

/// `lead · middle · tail` on one line where only [middle] shrinks.
class _JoinedLine extends StatelessWidget {
  const _JoinedLine({super.key, this.lead, this.middle, this.tail});
  final String? lead, middle, tail;

  @override
  Widget build(BuildContext context) {
    final style = Theme.of(context).textTheme.bodyMedium;
    final parts = <Widget>[];
    void sep() {
      if (parts.isNotEmpty) parts.add(Text(' · ', style: style));
    }

    if (lead != null) parts.add(Text(lead!, style: style));
    if (middle != null) {
      sep();
      parts.add(
        Flexible(
          child: Text(
            middle!,
            style: style,
            maxLines: 1,
            overflow: TextOverflow.ellipsis,
          ),
        ),
      );
    }
    if (tail != null) {
      sep();
      parts.add(Text(tail!, style: style));
    }
    return Row(children: parts);
  }
}

/// The Download for offline listening state of a book: how many parts are on
/// the phone, what the computer is still doing, pause/resume.
class _BookDownloadBlock extends StatelessWidget {
  const _BookDownloadBlock({required this.book, required this.doc});
  final BookDownloader book;
  final DocSummary doc;

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final dm = Deps.of(context).downloads;
    final muted = theme.textTheme.bodySmall?.copyWith(
      color: theme.colorScheme.onSurfaceVariant,
    );
    return ListenableBuilder(
      listenable: book,
      builder: (context, _) {
        final p = book.shown;
        final st = book.status;
        final done = book.isComplete;
        final headline = switch (st) {
          BookDownloadStatus.complete => 'Saved on this phone',
          BookDownloadStatus.paused => 'Download paused',
          BookDownloadStatus.offline =>
            'Waiting for your computer to be in reach',
          BookDownloadStatus.storageFull => storageFullHeadline,
          BookDownloadStatus.starting => 'Starting the download…',
          _ => 'Saving to this phone…',
        };
        return Padding(
          key: Key('book-download-${doc.id}'),
          padding: const EdgeInsets.only(bottom: 12),
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              Row(
                children: [
                  if (done)
                    Padding(
                      padding: const EdgeInsets.only(right: 8),
                      child: Icon(
                        Icons.check_circle_rounded,
                        color: theme.colorScheme.primary,
                      ),
                    ),
                  Expanded(
                    child: Text(headline, style: theme.textTheme.bodyLarge),
                  ),
                  if (st == BookDownloadStatus.paused)
                    TextButton(
                      key: const Key('resume-parts'),
                      onPressed: () => dm.resumeBook(doc.id),
                      child: const Text('Resume'),
                    )
                  else if (!done)
                    TextButton(
                      key: const Key('pause-parts'),
                      onPressed: () => dm.pauseBook(doc.id),
                      child: const Text('Pause'),
                    ),
                ],
              ),
              if (!done) ...[
                const SizedBox(height: 6),
                ClipRRect(
                  borderRadius: BorderRadius.circular(2),
                  child: LinearProgressIndicator(
                    key: const Key('parts-progress'),
                    value: p.total == 0 ? null : p.fraction,
                    minHeight: 4,
                  ),
                ),
              ],
              const SizedBox(height: 6),
              if (p.total > 0)
                Text(
                  chunkProgressText(p),
                  key: const Key('parts-text'),
                  style: muted,
                ),
              if (st == BookDownloadStatus.storageFull)
                Text(storageFullHint, style: muted)
              else if (!done)
                Text(
                  bookDownloadHint(
                    keepsGoing:
                        st == BookDownloadStatus.starting ||
                        st == BookDownloadStatus.transferring ||
                        st == BookDownloadStatus.waiting,
                  ),
                  style: muted,
                ),
              if (book.failedParts > 0)
                Text(
                  "Your computer couldn't prepare ${book.failedParts} "
                  '${book.failedParts == 1 ? 'part' : 'parts'}; they are left out.',
                  style: muted,
                ),
            ],
          ),
        );
      },
    );
  }
}
