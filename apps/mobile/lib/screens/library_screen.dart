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

  List<Widget> _sections(Deps deps, List<DocSummary> docs) {
    final phone = _phoneTimes(deps);
    final searching = _query.trim().isNotEmpty;
    final shown = sortDocs(filterDocs(docs, _query), _sort, phoneTimes: phone);
    final cont = searching
        ? const <DocSummary>[]
        : continueDocs(docs, phoneTimes: phone, limit: 10);
    if (searching && shown.isEmpty) {
      return [
        Padding(
          padding: const EdgeInsets.all(48),
          child: Center(
            child: Text(
              'No books match "${_query.trim()}".',
              key: const Key('no-matches'),
              textAlign: TextAlign.center,
            ),
          ),
        ),
      ];
    }
    return [
      if (cont.isNotEmpty) ...[
        const _SectionHeader('Continue'),
        _ContinueRail(docs: cont, onTap: (d) => _resume(deps, d)),
        _SectionHeader('All books', trailing: '${docs.length}'),
      ],
      for (final d in shown) _DocTile(d, () => _openBook(d)),
    ];
  }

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
        return Scaffold(
          appBar: AppBar(
            title: _searching
                ? TextField(
                    key: const Key('search-field'),
                    controller: _searchCtl,
                    autofocus: true,
                    textInputAction: TextInputAction.search,
                    decoration: const InputDecoration(
                      hintText: 'Search your books',
                      border: InputBorder.none,
                    ),
                    onChanged: (v) => setState(() => _query = v),
                  )
                : const Text('Library'),
            actions: [
              if (!_searching) const ConnectionDot(),
              if (!_searching)
                IconButton(
                  key: const Key('send-book'),
                  tooltip: 'Send a book',
                  icon: const Icon(Icons.upload_file),
                  onPressed: _pick,
                ),
              IconButton(
                key: const Key('search-button'),
                tooltip: _searching ? 'Close search' : 'Search',
                icon: Icon(_searching ? Icons.close : Icons.search),
                onPressed: _toggleSearch,
              ),
              PopupMenuButton<LibrarySort>(
                key: const Key('sort-button'),
                tooltip: 'Sort',
                icon: const Icon(Icons.sort),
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
            ],
          ),
          body: RefreshIndicator(
            onRefresh: _load,
            child: ListView(
              controller: _scroll,
              physics: const AlwaysScrollableScrollPhysics(),
              padding: const EdgeInsets.only(bottom: 16),
              children: [
                if (uploads.isNotEmpty) _UploadsCard(deps.uploads),
                if (_error != null)
                  Padding(
                    padding: const EdgeInsets.all(16),
                    child: Text(_error!),
                  ),
                if (docs == null && _error == null)
                  Padding(
                    padding: const EdgeInsets.all(48),
                    child: Center(
                      child: Text(
                        app.status == ConnStatus.connecting
                            ? 'Loading…'
                            : 'Pull down to refresh once connected.',
                        textAlign: TextAlign.center,
                      ),
                    ),
                  ),
                if (docs != null && docs.isEmpty)
                  const Padding(
                    padding: EdgeInsets.all(48),
                    child: Center(
                      child: Text(
                        'No books yet. Send one with the button below.',
                      ),
                    ),
                  ),
                if (docs != null && docs.isNotEmpty) ..._sections(deps, docs),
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
      padding: const EdgeInsets.fromLTRB(16, 12, 16, 4),
      child: Row(
        children: [
          Text(text, style: theme.textTheme.titleSmall),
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
        scaler.scale(theme.textTheme.labelMedium?.fontSize ?? 12) * 1.4 * 2;
    final height = 120 + 8 + titleH + 6 + 3 + 8;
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
            width: 84,
            child: InkWell(
              key: Key('continue-${d.id}'),
              borderRadius: BorderRadius.circular(8),
              onTap: () => onTap(d),
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  CoverImage(d, width: 84, height: 120),
                  const SizedBox(height: 8),
                  Text(
                    d.title,
                    maxLines: 2,
                    overflow: TextOverflow.ellipsis,
                    style: theme.textTheme.labelMedium,
                  ),
                  const Spacer(),
                  ClipRRect(
                    borderRadius: BorderRadius.circular(2),
                    child: LinearProgressIndicator(
                      value: fraction,
                      minHeight: 3,
                    ),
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
                const Expanded(
                  child: Text(
                    'Uploads',
                    style: TextStyle(fontWeight: FontWeight.w600),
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
                            icon: const Icon(Icons.refresh),
                            onPressed: () => uploads.retry(i),
                          ),
                          IconButton(
                            icon: const Icon(Icons.close),
                            onPressed: () => uploads.remove(i),
                          ),
                        ],
                      )
                    : i.status == UploadStatus.queued
                    ? IconButton(
                        icon: const Icon(Icons.close),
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
