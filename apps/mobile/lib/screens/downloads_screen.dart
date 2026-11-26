import 'package:flutter/material.dart';

import '../app.dart';
import '../logic/download_text.dart';
import '../logic/history.dart';
import '../logic/labels.dart';
import '../player/left_off_text.dart';
import '../player/logic/timeline_map.dart' show formatHms;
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
import '../widgets/export_error.dart';
import 'book_screen.dart' show formatBytes;

class DownloadsScreen extends StatefulWidget {
  const DownloadsScreen({super.key});

  @override
  State<DownloadsScreen> createState() => _DownloadsScreenState();
}

class _DownloadsScreenState extends State<DownloadsScreen> {
  /// The desktop's view of each book (reading progress / finished), the same
  /// data the library rows use. Loaded while connected, empty otherwise.
  Map<String, DocSummary> _docs = {};
  bool _loaded = false, _loading = false;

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
    return Scaffold(
      appBar: AppBar(
        title: const Text('Downloads'),
        actions: const [ConnectionDot()],
      ),
      body: ListenableBuilder(
        listenable: Listenable.merge([dm, tracker, deps.app]),
        builder: (context, _) {
          final connected = deps.app.isConnected;
          if (!connected) {
            _loaded = false;
          } else if (!_loaded && !_loading) {
            WidgetsBinding.instance.addPostFrameCallback((_) {
              if (mounted) _loadDocs();
            });
          }
          // A finished export that is being downloaded shows once, under
          // "Downloading", not also as "Done -- downloading...".
          final preparing = [
            for (final e in tracker.exports)
              if (!(e.isDone &&
                  dm.active[e.jobId]?.status == ActiveStatus.running))
                e,
          ];
          final transfers = dm.active.values.toList();
          final partial = [
            for (final b in dm.books.values)
              if (!b.isComplete) b,
          ];
          final entries = _entries(dm);
          if (dm.downloads.isEmpty &&
              transfers.isEmpty &&
              preparing.isEmpty &&
              dm.books.isEmpty) {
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
                      'Nothing saved on this phone yet.\nOpen a book and choose "Download for offline listening".',
                      textAlign: TextAlign.center,
                      style: Theme.of(context).textTheme.bodyMedium?.copyWith(
                        color: cs.onSurfaceVariant,
                      ),
                    ),
                  ],
                ),
              ),
            );
          }
          return ListView(
            children: [
              if (preparing.isNotEmpty) ...[
                const _Header('Preparing on your computer'),
                for (final e in preparing) _PreparingTile(e),
              ],
              if (transfers.isNotEmpty || partial.isNotEmpty) ...[
                const _Header('Downloading'),
                if (!dm.backgroundAllowed &&
                    (transfers.isNotEmpty ||
                        partial.any((b) => !dm.isPaused(b.docId))))
                  ListTile(
                    key: const Key('background-hint'),
                    dense: true,
                    leading: const Icon(Icons.info_outline_rounded),
                    title: const Text(
                      'Downloads may pause when the screen is off.',
                    ),
                    trailing: TextButton(
                      onPressed: dm.requestBackgroundAllowance,
                      child: const Text('Allow'),
                    ),
                  ),
                for (final a in transfers) _TransferTile(a),
                for (final b in partial) _PartsTile(b),
              ],
              if (entries.isNotEmpty) ...[
                const _Header('On this phone'),
                _Storage(dm),
                for (final g in entries)
                  _BookTile(g, desktopDoc: connected ? _docs[g.docId] : null),
              ],
            ],
          );
        },
      ),
    );
  }
}

class _Header extends StatelessWidget {
  const _Header(this.text);
  final String text;
  @override
  Widget build(BuildContext context) => Padding(
    padding: const EdgeInsets.fromLTRB(16, 16, 16, 4),
    child: Text(
      text,
      style: Theme.of(context).textTheme.labelLarge?.copyWith(
        color: Theme.of(context).colorScheme.onSurfaceVariant,
      ),
    ),
  );
}

class _PreparingTile extends StatelessWidget {
  const _PreparingTile(this.e);
  final TrackedExport e;

  @override
  Widget build(BuildContext context) {
    final deps = Deps.of(context);
    final tracker = deps.tracker;
    final active = deps.downloads.active[e.jobId];
    Widget sub;
    Widget? trailing;
    if (e.isFailed) {
      final err = friendlyExportError(e.message);
      sub = FailedExport(err);
      trailing = Row(
        mainAxisSize: MainAxisSize.min,
        children: [
          TextButton(
            onPressed: () => tracker.retry(e.jobId),
            child: const Text('Retry'),
          ),
          TextButton(
            onPressed: () => tracker.dismiss(e.jobId),
            child: const Text('Dismiss'),
          ),
        ],
      );
    } else if (e.isDone) {
      final failed = active?.status == ActiveStatus.failed;
      sub = Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          if (!failed) const LinearProgressIndicator(),
          Text(
            failed
                ? 'Ready, but the download failed: ${active!.error}'
                : 'Ready — downloading to your phone…',
          ),
        ],
      );
      if (failed) {
        trailing = TextButton(
          onPressed: () => tracker.retryDownload(e.jobId),
          child: const Text('Retry'),
        );
      }
    } else {
      final f = e.fraction;
      sub = Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          LinearProgressIndicator(value: f > 0 ? f : null),
          Text(
            exportProgressText(stage: e.stage, message: e.message, fraction: f),
          ),
        ],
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
    return Card(
      child: ListTile(
        title: Text(e.title, maxLines: 2, overflow: TextOverflow.ellipsis),
        isThreeLine: true,
        subtitle: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [Text(formatLabel(e.format)), sub],
        ),
        trailing: trailing,
      ),
    );
  }
}

class _TransferTile extends StatelessWidget {
  const _TransferTile(this.a);
  final ActiveDownload a;
  @override
  Widget build(BuildContext context) {
    final dm = Deps.of(context).downloads;
    final failed = a.status == ActiveStatus.failed;
    return Card(
      child: ListTile(
        title: Text(a.docTitle),
        subtitle: failed
            ? Text('Failed: ${a.error}')
            : Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  LinearProgressIndicator(value: a.fraction),
                  if (a.fraction != null) Text(percentLabel(a.fraction!)),
                ],
              ),
        trailing: IconButton(
          tooltip: failed ? 'Dismiss' : 'Cancel download',
          icon: const Icon(Icons.close_rounded),
          onPressed: () =>
              failed ? dm.dismissFailed(a.exportId) : dm.cancel(a.exportId),
        ),
      ),
    );
  }
}

/// One book on this phone: its audiobook files and/or its parts saved chunk
/// by chunk (once the whole book is there).
class _Entry {
  _Entry(this.docId, this.title);
  final String docId;
  final String title;
  final List<Download> files = [];
  BookDownloader? parts;
}

/// Books fully saved on the phone, files of the same book (e.g. the
/// audiobook and the MP3) together.
List<_Entry> _entries(DownloadManager dm) {
  final byDoc = <String, _Entry>{};
  for (final d in dm.downloads) {
    byDoc.putIfAbsent(d.docId, () => _Entry(d.docId, d.docTitle)).files.add(d);
  }
  for (final b in dm.books.values) {
    if (!b.isComplete) continue;
    byDoc.putIfAbsent(b.docId, () => _Entry(b.docId, b.title)).parts = b;
  }
  return byDoc.values.toList();
}

/// A book being saved part by part: how far, what the computer is doing,
/// play what is there already.
class _PartsTile extends StatelessWidget {
  const _PartsTile(this.b);
  final BookDownloader b;

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final dm = Deps.of(context).downloads;
    final muted = theme.textTheme.bodySmall?.copyWith(
      color: theme.colorScheme.onSurfaceVariant,
    );
    return ListenableBuilder(
      listenable: b,
      builder: (context, _) {
        final p = b.shown;
        final paused = b.status == BookDownloadStatus.paused;
        final status = switch (b.status) {
          BookDownloadStatus.paused => 'Paused',
          BookDownloadStatus.offline =>
            'Waiting for your computer to be in reach',
          BookDownloadStatus.storageFull => storageFullText,
          BookDownloadStatus.starting => 'Starting…',
          _ => null,
        };
        return Card(
          key: Key('parts-${b.docId}'),
          child: Padding(
            padding: const EdgeInsets.fromLTRB(16, 12, 8, 12),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Text(
                  b.title,
                  maxLines: 2,
                  overflow: TextOverflow.ellipsis,
                  style: theme.textTheme.titleSmall,
                ),
                const SizedBox(height: 8),
                Padding(
                  padding: const EdgeInsets.only(right: 8),
                  child: ClipRRect(
                    borderRadius: BorderRadius.circular(2),
                    child: LinearProgressIndicator(
                      value: p.total == 0 ? null : p.fraction,
                      minHeight: 4,
                    ),
                  ),
                ),
                const SizedBox(height: 6),
                if (p.total > 0)
                  Text(
                    chunkProgressText(p),
                    key: Key('parts-text-${b.docId}'),
                    style: muted,
                  ),
                if (status != null) Text(status, style: muted),
                Row(
                  children: [
                    if (p.saved > 0)
                      Expanded(
                        child: Align(
                          alignment: Alignment.centerLeft,
                          child: TextButton.icon(
                            key: Key('play-parts-${b.docId}'),
                            onPressed: () => openSavedParts(
                              context,
                              b.manifest?.toDoc() ??
                                  DocSummary(
                                    id: b.docId,
                                    title: b.title,
                                    filename: '',
                                    format: '',
                                    status: 'ready',
                                    hasCover: false,
                                  ),
                            ),
                            icon: const Icon(Icons.play_arrow_rounded),
                            label: const Text('Play what is saved'),
                          ),
                        ),
                      )
                    else
                      const Spacer(),
                    TextButton(
                      key: Key('toggle-parts-${b.docId}'),
                      onPressed: () => paused
                          ? dm.resumeBook(b.docId)
                          : dm.pauseBook(b.docId),
                      child: Text(paused ? 'Resume' : 'Pause'),
                    ),
                    IconButton(
                      key: Key('delete-parts-${b.docId}'),
                      tooltip: 'Delete from this phone',
                      icon: const Icon(Icons.delete_outline_rounded),
                      onPressed: () => _confirmDeleteParts(context, dm, b),
                    ),
                  ],
                ),
              ],
            ),
          ),
        );
      },
    );
  }
}

Future<void> _confirmDeleteParts(
  BuildContext context,
  DownloadManager dm,
  BookDownloader b,
) async {
  final ok = await showDialog<bool>(
    context: context,
    builder: (c) => AlertDialog(
      title: const Text('Delete from this phone?'),
      content: Text(
        '"${b.title}" (${sizeText(b.progress.bytes)}) will be removed from this phone. It stays on your computer.',
      ),
      actions: [
        TextButton(
          onPressed: () => Navigator.pop(c, false),
          child: const Text('Cancel'),
        ),
        FilledButton(
          onPressed: () => Navigator.pop(c, true),
          child: const Text('Delete'),
        ),
      ],
    ),
  );
  if (ok == true) await dm.deleteBook(b.docId);
}

/// Audiobooks and total size at the top of "On this phone".
class _Storage extends StatelessWidget {
  const _Storage(this.dm);
  final DownloadManager dm;
  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final n = {
      for (final d in dm.downloads) d.docId,
      for (final b in dm.books.keys) b,
    }.length;
    return Padding(
      padding: const EdgeInsets.fromLTRB(16, 0, 16, 4),
      child: Text(
        '$n ${n == 1 ? 'book' : 'books'} · ${formatBytes(dm.totalBytes)}',
        key: const Key('storage-total'),
        style: theme.textTheme.bodySmall?.copyWith(
          color: theme.colorScheme.onSurfaceVariant,
        ),
      ),
    );
  }
}

/// One row per book: cover, how far you are, a chip per saved format. Delete
/// lives behind the overflow button / long-press, away from Play.
class _BookTile extends StatelessWidget {
  const _BookTile(this.entry, {this.desktopDoc});
  final _Entry entry;

  /// The desktop's view of this book; null when unknown or not connected.
  final DocSummary? desktopDoc;

  List<Download> get files => entry.files;

  DocSummary get _doc =>
      entry.parts?.manifest?.toDoc() ??
      DocSummary(
        id: entry.docId,
        title: entry.title,
        filename: '',
        format: '',
        status: 'ready',
        hasCover: false,
      );

  /// What a tap on the row plays: the audiobook file, else the saved parts.
  Download get _main => files.isEmpty
      ? streamDownloadFor(_doc)
      : files.firstWhere((d) => d.format == 'm4b', orElse: () => files.first);

  void _play(BuildContext context) => files.isEmpty
      ? openSavedParts(context, _doc)
      : openPlayer(context, _main);

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final main = _main;
    final muted = theme.textTheme.bodySmall?.copyWith(
      color: theme.colorScheme.onSurfaceVariant,
    );
    return InkWell(
      key: Key('book-${main.docId}'),
      onTap: () => _play(context),
      onLongPress: () => _showActions(context),
      child: Padding(
        padding: const EdgeInsets.fromLTRB(16, 6, 4, 6),
        child: Row(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            SizedBox(
              width: 48,
              child: Center(
                child: CoverImage.id(
                  main.docId,
                  width: 48,
                  height: 72,
                  natural: true,
                ),
              ),
            ),
            const SizedBox(width: 12),
            Expanded(
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Text(
                    entry.title,
                    maxLines: 2,
                    overflow: TextOverflow.ellipsis,
                    style: theme.textTheme.titleSmall,
                  ),
                  const SizedBox(height: 2),
                  ListeningState(
                    download: main,
                    doc: desktopDoc,
                    manifest: entry.parts?.manifest,
                    builder: (context, ms, map) {
                      final total = map?.timeline.durationMs ?? 0;
                      final d = desktopDoc;
                      // Same words as the library row: a book the desktop
                      // says is finished is Finished here too.
                      final finished = d != null && isFinished(d);
                      final started = !finished && ms != null && ms > 0;
                      final desktopOnly =
                          !started && d != null && hasDesktopHistory(d);
                      final text = finished || desktopOnly
                          ? progressText(d)
                          : !started
                          ? 'Not started'
                          : total > 0
                          ? '${formatHms(ms)} of ${formatHms(total)}'
                          : '${formatHms(ms)} listened';
                      return Column(
                        crossAxisAlignment: CrossAxisAlignment.start,
                        children: [
                          Text(
                            text,
                            key: const Key('left-off-subtitle'),
                            style: muted,
                          ),
                          const SizedBox(height: 6),
                          ClipRRect(
                            borderRadius: BorderRadius.circular(2),
                            child: LinearProgressIndicator(
                              key: const Key('download-progress'),
                              value: finished
                                  ? 1.0
                                  : started && total > 0
                                  ? (ms / total).clamp(0.0, 1.0)
                                  : desktopOnly
                                  ? (d.readingProgress ?? 0).clamp(0.0, 1.0)
                                  : 0,
                              minHeight: 3,
                            ),
                          ),
                        ],
                      );
                    },
                  ),
                  const SizedBox(height: 8),
                  Wrap(
                    spacing: 8,
                    runSpacing: 4,
                    children: [
                      for (final d in files)
                        ActionChip(
                          key: Key('chip-${d.format}'),
                          avatar: const Icon(
                            Icons.play_arrow_rounded,
                            size: 18,
                          ),
                          label: Text(
                            '${formatShort(d.format)} · ${formatBytes(d.sizeBytes)}',
                          ),
                          onPressed: () => openPlayer(context, d),
                        ),
                      if (entry.parts != null)
                        ActionChip(
                          key: const Key('chip-parts'),
                          avatar: const Icon(
                            Icons.play_arrow_rounded,
                            size: 18,
                          ),
                          label: Text(
                            'Saved parts · ${formatBytes(entry.parts!.progress.bytes)}',
                          ),
                          onPressed: () => openSavedParts(context, _doc),
                        ),
                    ],
                  ),
                ],
              ),
            ),
            IconButton(
              key: Key('more-${main.docId}'),
              tooltip: 'More',
              icon: const Icon(Icons.more_vert_rounded),
              onPressed: () => _showActions(context),
            ),
          ],
        ),
      ),
    );
  }

  Future<void> _showActions(BuildContext context) async {
    final dm = Deps.of(context).downloads;
    final parts = entry.parts;
    final count = files.length + (parts == null ? 0 : 1);
    final pick = await showModalBottomSheet<Object>(
      context: context,
      showDragHandle: true,
      builder: (ctx) => SafeArea(
        child: Column(
          mainAxisSize: MainAxisSize.min,
          children: [
            Padding(
              padding: const EdgeInsets.fromLTRB(16, 0, 16, 8),
              child: Align(
                alignment: Alignment.centerLeft,
                child: Text(
                  entry.title,
                  maxLines: 2,
                  overflow: TextOverflow.ellipsis,
                  style: Theme.of(ctx).textTheme.titleSmall,
                ),
              ),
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
                      ? 'Delete from this phone'
                      : 'Delete ${formatShort(d.format)} from this phone',
                  style: TextStyle(color: Theme.of(ctx).colorScheme.error),
                ),
                subtitle: Text(formatBytes(d.sizeBytes)),
                onTap: () => Navigator.pop(ctx, d),
              ),
            if (parts != null)
              ListTile(
                key: const Key('delete-parts'),
                leading: const Icon(Icons.delete_outline_rounded),
                title: Text(
                  count == 1
                      ? 'Delete from this phone'
                      : 'Delete saved parts from this phone',
                ),
                subtitle: Text(formatBytes(parts.progress.bytes)),
                onTap: () => Navigator.pop(ctx, parts),
              ),
          ],
        ),
      ),
    );
    if (!context.mounted) return;
    if (pick is Download) {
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
    final ok = await showDialog<bool>(
      context: context,
      builder: (c) => AlertDialog(
        title: const Text('Delete from this phone?'),
        content: Text(
          '"${d.docTitle}" (${formatShort(d.format)}, ${formatBytes(d.sizeBytes)}) will be removed from this phone. It stays on your computer.',
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.pop(c, false),
            child: const Text('Cancel'),
          ),
          FilledButton(
            onPressed: () => Navigator.pop(c, true),
            child: const Text('Delete'),
          ),
        ],
      ),
    );
    if (ok == true) await dm.delete(d);
  }
}
