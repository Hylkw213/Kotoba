import 'package:file_picker/file_picker.dart';
import 'package:flutter/material.dart';

import '../app.dart';
import '../protocol/models.dart';
import '../state/app_state.dart';
import '../state/upload_manager.dart';
import '../storage/stores.dart';
import '../logic/history.dart';
import '../logic/library_view.dart';
import '../player/player_entry.dart';
import '../widgets/connection_banner.dart';
import '../widgets/cover.dart';
import '../storage/download.dart';
import '../widgets/doc_card.dart';
import '../widgets/error_state.dart';
import '../widgets/skeleton.dart';
import 'book_screen.dart';

class LibraryScreen extends StatefulWidget {
  const LibraryScreen({super.key});
  @override
  State<LibraryScreen> createState() => _LibraryScreenState();
}

class _LibraryScreenState extends State<LibraryScreen> {
  List<DocSummary>? _docs;
  String? _error;
  bool _loading = false;
  int _seenVersion = -1;
  bool _wasConnected = false;
  bool _searching = false;
  String _query = '';
  LibrarySort _sort = LibrarySort.recent;
  final _scroll = ScrollController();
  final _searchCtl = TextEditingController();

  @override
  void dispose() {
    _scroll.dispose();
    _searchCtl.dispose();
    super.dispose();
  }

  void _toggleSearch() => setState(() {
    _searching = !_searching;
    if (!_searching) {
      _query = '';
      _searchCtl.clear();
    }
  });

  /// Tapping a Continue cover resumes playback right away: the downloaded
  /// file when there is one, else a stream while connected, else the book
  /// screen.
  Future<void> _resume(Deps deps, DocSummary d) async {
    final dl = _downloadFor(deps, d.id);
    if (deps.player != null) {
      if (dl != null) return openPlayer(context, dl);
      if (deps.app.isConnected && d.isReady) {
        try {
          return await openStreamPlayer(context, d);
        } catch (e) {
          deps.app.noteTransportError(e);
          if (!mounted) return;
          ScaffoldMessenger.of(context).showSnackBar(
            const SnackBar(content: Text('Could not start streaming')),
          );
          return;
        }
      }
    }
    _openBook(d);
  }

  void _openBook(DocSummary d) => Navigator.of(
    context,
  ).push(MaterialPageRoute<void>(builder: (_) => BookScreen(doc: d)));

  Future<void> _load() async {
    final app = Deps.of(context).app;
    if (_loading) return;
    if (!app.isConnected) {
      // Pull-to-refresh while disconnected: try to reconnect first.
      await app.reconnect();
      if (!app.isConnected) return;
    }
    _loading = true;
    try {
      final docs = await app.api!.listDocs();
      if (mounted) {
        setState(() {
          _docs = docs;
          _error = null;
        });
      }
    } catch (e) {
      app.noteTransportError(e);
      if (mounted) {
        setState(
          () => _error = e is ApiException
              ? 'Your computer returned an error (${e.status})'
              : 'Could not load the library',
        );
      }
    } finally {
      _loading = false;
    }
  }

  Future<void> _pick() async {
    final uploads = Deps.of(context).uploads;
    final messenger = ScaffoldMessenger.of(context);
    final res = await FilePicker.pickFiles(
      type: FileType.custom,
      allowedExtensions: const ['pdf', 'epub'],
    );
    var n = 0;
    for (final f in res) {
      if (f.path != null && await uploads.enqueue(f.path!, name: f.name)) n++;
    }
    messenger.showSnackBar(
      SnackBar(
        content: Text(
          n == 0 ? 'No book selected' : 'Queued $n book${n == 1 ? '' : 's'}',
        ),
      ),
    );
  }

  Download? _downloadFor(Deps deps, String docId) {
    for (final d in deps.downloads.downloads) {
      if (d.docId == docId) return d;
    }
    return null;
  }

  /// When the phone last saved a listening position per doc.
  Map<String, DateTime> _phoneTimes(Deps deps) {
    final store = deps.player?.store;
    final out = <String, DateTime>{};
    if (store == null) return out;
    for (final d in deps.downloads.downloads) {
      final t = store.position(d.exportId)?.updatedAt;
      if (t != null && (out[d.docId] == null || t.isAfter(out[d.docId]!))) {
        out[d.docId] = t;
      }
    }
    return out;
  }

  static int _columns(double width) =>
      width < 600 ? 3 : (width / 160).floor().clamp(4, 8);

  Widget _grid(BuildContext context, List<Widget> Function(double w) cells) {
    return SliverPadding(
      padding: const EdgeInsets.fromLTRB(16, 4, 16, 16),
      sliver: SliverLayoutBuilder(
        builder: (context, c) {
          final cols = _columns(c.crossAxisExtent + 32);
          const gap = 12.0;
          final w = (c.crossAxisExtent - gap * (cols - 1)) / cols;
          return SliverGrid(
            gridDelegate: SliverGridDelegateWithFixedCrossAxisCount(
              crossAxisCount: cols,
              mainAxisSpacing: 16,
              crossAxisSpacing: gap,
              mainAxisExtent: DocCard.extentFor(context, w),
            ),
            delegate: SliverChildListDelegate(cells(w)),
          );
        },
      ),
    );
  }

  List<Widget> _sections(Deps deps, List<DocSummary> docs) {
    final phone = _phoneTimes(deps);
    final searching = _query.trim().isNotEmpty;
    final shown = sortDocs(filterDocs(docs, _query), _sort, phoneTimes: phone);
    final cont = searching
        ? const <DocSummary>[]
        : continueDocs(docs, phoneTimes: phone, limit: 10);
    if (searching && shown.isEmpty) {
      return [
        SliverToBoxAdapter(
          child: Padding(
            padding: const EdgeInsets.all(48),
            child: Center(
              child: Text(
                'No books match "${_query.trim()}".',
                key: const Key('no-matches'),
                textAlign: TextAlign.center,
              ),
            ),
          ),
        ),
      ];
    }
    return [
      if (cont.isNotEmpty) ...[
        const SliverToBoxAdapter(child: _SectionHeader('Continue')),
        SliverToBoxAdapter(
          child: _ContinueRail(docs: cont, onTap: (d) => _resume(deps, d)),
        ),
        SliverToBoxAdapter(
          child: _SectionHeader('All books', trailing: '${docs.length}'),
        ),
      ],
      _grid(
        context,
        (_) => [for (final d in shown) _DocTile(d, () => _openBook(d))],
      ),
    ];
  }

  /// Placeholder grid shaped like the library while it loads.
  Widget _skeleton() => SliverMainAxisGroup(
    slivers: [
      const SliverToBoxAdapter(child: _SectionHeader('All books')),
      _grid(
        context,
        (w) => [
          for (var i = 0; i < 9; i++)
            Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                SkeletonCover(width: w),
                const SizedBox(height: 8),
                SkeletonLine(width: w * 0.85, height: 14),
                const SizedBox(height: 6),
                SkeletonLine(width: w * 0.5),
              ],
            ),
        ],
      ),
    ],
  );

  @override
  Widget build(BuildContext context) {
    final deps = Deps.of(context);
    return ListenableBuilder(
      listenable: Listenable.merge([deps.app, deps.uploads, deps.downloads]),
      builder: (context, _) {
        final app = deps.app;
        // Reload on (re)connect and after uploads finish.
        if ((app.isConnected && !_wasConnected) ||
            app.libraryVersion != _seenVersion) {
          _seenVersion = app.libraryVersion;
          if (app.isConnected) {
            WidgetsBinding.instance.addPostFrameCallback((_) => _load());
          }
        }
        _wasConnected = app.isConnected;
        final uploads = deps.uploads.items;
        final docs = _docs;
        final cs = Theme.of(context).colorScheme;
        final actions = <Widget>[
          if (!_searching) const ConnectionDot(),
          if (!_searching)
            IconButton(
              key: const Key('send-book'),
              tooltip: 'Send a book',
              icon: const Icon(Icons.upload_file_rounded),
              onPressed: _pick,
            ),
          IconButton(
            key: const Key('search-button'),
            tooltip: _searching ? 'Close search' : 'Search',
            icon: Icon(_searching ? Icons.close_rounded : Icons.search_rounded),
            onPressed: _toggleSearch,
          ),
          PopupMenuButton<LibrarySort>(
            key: const Key('sort-button'),
            tooltip: 'Sort',
            icon: const Icon(Icons.sort_rounded),
            initialValue: _sort,
            onSelected: (v) => setState(() => _sort = v),
            itemBuilder: (_) => [
              for (final v in LibrarySort.values)
                CheckedPopupMenuItem(
                  key: Key('sort-${v.name}'),
                  value: v,
                  checked: v == _sort,
                  child: Text(v.label),
                ),
            ],
          ),
        ];
        final Widget bar = _searching
            ? SliverAppBar(
                pinned: true,
                title: TextField(
                  key: const Key('search-field'),
                  controller: _searchCtl,
                  autofocus: true,
                  textInputAction: TextInputAction.search,
                  decoration: const InputDecoration(
                    hintText: 'Search your books',
                    border: InputBorder.none,
                  ),
                  onChanged: (v) => setState(() => _query = v),
                ),
                actions: actions,
              )
            : SliverAppBar.large(
                pinned: true,
                title: const Text('Library'),
                actions: actions,
              );
        final unreachable =
            docs == null &&
            !app.isConnected &&
            app.status != ConnStatus.connecting;
        return Scaffold(
          body: RefreshIndicator(
            onRefresh: _load,
            child: CustomScrollView(
              controller: _scroll,
              physics: const AlwaysScrollableScrollPhysics(),
              slivers: [
                bar,
                if (uploads.isNotEmpty)
                  SliverToBoxAdapter(child: _UploadsCard(deps.uploads)),
                if (_error != null && docs != null)
                  SliverToBoxAdapter(
                    child: ListTile(
                      leading: Icon(
                        Icons.error_outline_rounded,
                        color: cs.error,
                      ),
                      title: Text(_error!),
                      trailing: TextButton(
                        onPressed: _load,
                        child: const Text('Try again'),
                      ),
                    ),
                  ),
                if (unreachable)
                  SliverFillRemaining(
                    hasScrollBody: false,
                    child: ErrorState(
                      key: const Key('library-unreachable'),
                      icon: Icons.wifi_off_rounded,
                      title: "Can't reach Kotoba on your computer",
                      message:
                          'Make sure Kotoba is open and on the same Wi-Fi.',
                      onRetry: _load,
                    ),
                  )
                else if (docs == null && _error != null)
                  SliverFillRemaining(
                    hasScrollBody: false,
                    child: ErrorState(
                      key: const Key('library-error'),
                      title: _error!,
                      message: 'Make sure Kotoba is open on your computer.',
                      onRetry: _load,
                    ),
                  )
                else if (docs == null)
                  _skeleton()
                else if (docs.isEmpty)
                  const SliverToBoxAdapter(
                    child: Padding(
                      padding: EdgeInsets.all(48),
                      child: Center(
                        child: Text(
                          'No books yet. Send one with the button above.',
                          textAlign: TextAlign.center,
                        ),
                      ),
                    ),
                  )
                else
                  ..._sections(deps, docs),
              ],
            ),
          ),
        );
      },
    );
  }
}

class _DocTile extends StatelessWidget {
  const _DocTile(this.doc, this.onTap);
  final DocSummary doc;
  final VoidCallback onTap;
  @override
  Widget build(BuildContext context) => DocCard(doc: doc, onTap: onTap);
}

class _SectionHeader extends StatelessWidget {
  const _SectionHeader(this.text, {this.trailing});
  final String text;
  final String? trailing;
  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    return Padding(
      padding: const EdgeInsets.fromLTRB(16, 16, 16, 8),
      child: Row(
        children: [
          Text(text, style: theme.textTheme.titleMedium),
          if (trailing != null) ...[
            const SizedBox(width: 8),
            Text(
              trailing!,
              style: theme.textTheme.labelMedium?.copyWith(
                color: theme.colorScheme.onSurfaceVariant,
              ),
            ),
          ],
        ],
      ),
    );
  }
}

/// Horizontal rail of the books you were last in; a tap resumes playback.
class _ContinueRail extends StatelessWidget {
  const _ContinueRail({required this.docs, required this.onTap});
  final List<DocSummary> docs;
  final void Function(DocSummary) onTap;

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final scaler = MediaQuery.textScalerOf(context);
    final titleH =
        scaler.scale(theme.textTheme.titleSmall?.fontSize ?? 14) * 1.5;
    final height = 210 + 8 + titleH * 2 + 4;
    return SizedBox(
      key: const Key('continue-rail'),
      height: height,
      child: ListView.separated(
        scrollDirection: Axis.horizontal,
        padding: const EdgeInsets.symmetric(horizontal: 16),
        itemCount: docs.length,
        separatorBuilder: (_, _) => const SizedBox(width: 12),
        itemBuilder: (context, i) {
          final d = docs[i];
          final fraction = isFinished(d)
              ? 1.0
              : (d.readingProgress ?? 0).clamp(0.0, 1.0);
          return SizedBox(
            width: 140,
            child: InkWell(
              key: Key('continue-${d.id}'),
              borderRadius: BorderRadius.circular(8),
              onTap: () => onTap(d),
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  // The progress bar sits on the cover's bottom edge.
                  Stack(
                    children: [
                      CoverImage(d, width: 140, height: 210, shadow: true),
                      Positioned(
                        left: 0,
                        right: 0,
                        bottom: 0,
                        child: ClipRRect(
                          borderRadius: const BorderRadius.vertical(
                            bottom: Radius.circular(4),
                          ),
                          child: LinearProgressIndicator(
                            value: fraction,
                            minHeight: 3,
                            backgroundColor: Colors.black.withValues(
                              alpha: 0.45,
                            ),
                            valueColor: const AlwaysStoppedAnimation(
                              Colors.white,
                            ),
                          ),
                        ),
                      ),
                    ],
                  ),
                  const SizedBox(height: 8),
                  Text(
                    d.title,
                    maxLines: 2,
                    overflow: TextOverflow.ellipsis,
                    style: theme.textTheme.titleSmall,
                  ),
                ],
              ),
            ),
          );
        },
      ),
    );
  }
}

class _UploadsCard extends StatelessWidget {
  const _UploadsCard(this.uploads);
  final UploadManager uploads;
  @override
  Widget build(BuildContext context) {
    final items = uploads.items;
    return Card(
      child: Padding(
        padding: const EdgeInsets.all(12),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Row(
              children: [
                Expanded(
                  child: Text(
                    'Uploads',
                    style: Theme.of(context).textTheme.titleSmall,
                  ),
                ),
                if (items.any((i) => i.status == UploadStatus.done))
                  TextButton(
                    onPressed: uploads.clearFinished,
                    child: const Text('Clear done'),
                  ),
              ],
            ),
            for (final i in items)
              ListTile(
                dense: true,
                contentPadding: EdgeInsets.zero,
                title: Text(
                  i.name,
                  maxLines: 1,
                  overflow: TextOverflow.ellipsis,
                ),
                subtitle: switch (i.status) {
                  UploadStatus.queued => Text(
                    i.error ?? 'Waiting for your computer',
                  ),
                  UploadStatus.uploading => LinearProgressIndicator(
                    value: i.progress,
                  ),
                  UploadStatus.done => const Text('Sent'),
                  UploadStatus.failed => Text(i.error ?? 'Failed'),
                },
                trailing: i.status == UploadStatus.failed
                    ? Row(
                        mainAxisSize: MainAxisSize.min,
                        children: [
                          IconButton(
                            icon: const Icon(Icons.refresh_rounded),
                            onPressed: () => uploads.retry(i),
                          ),
                          IconButton(
                            icon: const Icon(Icons.close_rounded),
                            onPressed: () => uploads.remove(i),
                          ),
                        ],
                      )
                    : i.status == UploadStatus.queued
                    ? IconButton(
                        icon: const Icon(Icons.close_rounded),
                        onPressed: () => uploads.remove(i),
                      )
                    : null,
              ),
          ],
        ),
      ),
    );
  }
}
