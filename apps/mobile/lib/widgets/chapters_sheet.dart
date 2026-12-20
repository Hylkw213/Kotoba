import 'package:flutter/material.dart';

import '../logic/export_chapters.dart';
import '../logic/labels.dart';
import '../protocol/kotoba_api.dart';

/// What the sheet was confirmed with. [chapters] null: every chapter is
/// selected, which is simply the whole book.
typedef ChaptersChoice = ({List<ExportChapter>? chapters, String format});

/// "Save some chapters": choose chapters of [docId] and the kind of file.
/// The list starts at the chapter with [currentChunkId] (where you are in
/// the book), which is selected already. Null when the sheet was closed.
Future<ChaptersChoice?> showChaptersSheet(
  BuildContext context, {
  required KotobaApi api,
  required String docId,
  String? currentChunkId,
}) {
  return showModalBottomSheet<ChaptersChoice>(
    context: context,
    showDragHandle: true,
    isScrollControlled: true,
    builder: (ctx) => SafeArea(
      child: ConstrainedBox(
        constraints: BoxConstraints(
          maxHeight: MediaQuery.sizeOf(ctx).height * 0.85,
        ),
        child: _ChaptersSheet(
          api: api,
          docId: docId,
          currentChunkId: currentChunkId,
        ),
      ),
    ),
  );
}

class _ChaptersSheet extends StatefulWidget {
  const _ChaptersSheet({
    required this.api,
    required this.docId,
    this.currentChunkId,
  });
  final KotobaApi api;
  final String docId;
  final String? currentChunkId;
  @override
  State<_ChaptersSheet> createState() => _ChaptersSheetState();
}

class _ChaptersSheetState extends State<_ChaptersSheet> {
  List<ExportChapter>? _chapters;
  bool _failed = false;
  final _selected = <String>{};
  String _format = 'm4b';
  final _scroll = ScrollController();

  @override
  void initState() {
    super.initState();
    _load();
  }

  @override
  void dispose() {
    _scroll.dispose();
    super.dispose();
  }

  Future<void> _load() async {
    setState(() => _failed = false);
    try {
      final api = widget.api, id = widget.docId;
      final (text, chunks, doc) = await (
        api.getBookText(id),
        api.getChunks(id),
        api.getDoc(id),
      ).wait;
      final e = doc.engineId, v = doc.voiceId;
      var durations = const <double?>[];
      if (e != null && v != null) {
        try {
          durations = await api.getDurations(id, e, v);
        } catch (_) {} // only the lengths are less exact
      }
      final list = exportChapters(
        chapters: text.chapters,
        chunks: chunks,
        durations: durations,
        startChapterId: doc.startChapterId,
        startSentenceId: doc.startSentenceId,
      );
      if (!mounted) return;
      final here = chunks
          .where((c) => c.id == widget.currentChunkId)
          .firstOrNull
          ?.chapterId;
      final at = list.indexWhere((c) => c.id == here);
      setState(() {
        _chapters = list;
        if (at >= 0) _selected.add(list[at].id);
      });
      if (at > 0) {
        WidgetsBinding.instance.addPostFrameCallback((_) => _showRow(at));
      }
    } catch (_) {
      if (mounted) setState(() => _failed = true);
    }
  }

  /// Every row is as high as the first, so a row's place follows from the
  /// list's whole height.
  void _showRow(int i) {
    if (!_scroll.hasClients) return;
    final p = _scroll.position;
    final row =
        (p.maxScrollExtent + p.viewportDimension) / _chapters!.length * i;
    _scroll.jumpTo(row.clamp(0, p.maxScrollExtent));
  }

  @override
  Widget build(BuildContext context) {
    final tt = Theme.of(context).textTheme;
    final list = _chapters;
    return Column(
      mainAxisSize: MainAxisSize.min,
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        Padding(
          padding: const EdgeInsets.fromLTRB(16, 0, 16, 4),
          child: Text('Save some chapters', style: tt.titleMedium),
        ),
        Padding(
          padding: const EdgeInsets.fromLTRB(16, 0, 16, 8),
          child: Text(
            'Your computer makes one audio file of them for this phone.',
            style: tt.bodySmall,
          ),
        ),
        if (_failed)
          Padding(
            padding: const EdgeInsets.all(16),
            child: Column(
              children: [
                const Text("Couldn't get the chapters from your computer"),
                TextButton(onPressed: _load, child: const Text('Try again')),
              ],
            ),
          )
        else if (list == null)
          const Padding(
            padding: EdgeInsets.all(32),
            child: Center(child: CircularProgressIndicator()),
          )
        else if (list.length < 2)
          const Padding(
            padding: EdgeInsets.fromLTRB(16, 8, 16, 24),
            child: Text(
              'This book has no separate chapters. Save the whole book instead.',
              key: Key('no-chapters'),
            ),
          )
        else
          ..._picker(list),
      ],
    );
  }

  List<Widget> _picker(List<ExportChapter> list) {
    final chosen = [
      for (final c in list)
        if (_selected.contains(c.id)) c,
    ];
    final all = chosen.length == list.length;
    final ms = chosen.fold(0, (a, c) => a + c.ms);
    return [
      Padding(
        padding: const EdgeInsets.symmetric(horizontal: 8),
        child: Row(
          children: [
            TextButton(
              key: const Key('chapters-all'),
              onPressed: all
                  ? null
                  : () =>
                        setState(() => _selected.addAll(list.map((c) => c.id))),
              child: const Text('Select all'),
            ),
            TextButton(
              key: const Key('chapters-none'),
              onPressed: chosen.isEmpty
                  ? null
                  : () => setState(_selected.clear),
              child: const Text('Select none'),
            ),
          ],
        ),
      ),
      Flexible(
        child: ListView.builder(
          controller: _scroll,
          shrinkWrap: true,
          itemCount: list.length,
          prototypeItem: _row(list.first),
          itemBuilder: (_, i) => _row(list[i]),
        ),
      ),
      Padding(
        padding: const EdgeInsets.fromLTRB(16, 12, 16, 16),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            SegmentedButton<String>(
              segments: const [
                ButtonSegment(value: 'm4b', label: Text('M4B')),
                ButtonSegment(value: 'mp3', label: Text('MP3')),
              ],
              selected: {_format},
              onSelectionChanged: (s) => setState(() => _format = s.first),
            ),
            const SizedBox(height: 12),
            FilledButton(
              key: const Key('chapters-save'),
              onPressed: chosen.isEmpty
                  ? null
                  : () => Navigator.of(context).pop<ChaptersChoice>((
                      chapters: all ? null : chosen,
                      format: _format,
                    )),
              child: Text(
                chosen.isEmpty
                    ? 'Choose chapters'
                    : all
                    ? 'Save the whole book · ${hoursMinutes(ms)}'
                    : 'Save ${chosen.length} '
                          '${chosen.length == 1 ? 'chapter' : 'chapters'}'
                          ' · ${hoursMinutes(ms)}',
                textAlign: TextAlign.center,
              ),
            ),
          ],
        ),
      ),
    ];
  }

  Widget _row(ExportChapter c) => CheckboxListTile(
    key: Key('chapter-${c.id}'),
    dense: true,
    controlAffinity: ListTileControlAffinity.leading,
    value: _selected.contains(c.id),
    onChanged: (_) => setState(() {
      if (!_selected.remove(c.id)) _selected.add(c.id);
    }),
    title: Text(
      '${c.position}. ${c.title}',
      maxLines: 1,
      overflow: TextOverflow.ellipsis,
    ),
    subtitle: Text(
      c.missingMs == 0
          ? '${hoursMinutes(c.ms)} · already made'
          : hoursMinutes(c.ms),
      maxLines: 1,
      overflow: TextOverflow.ellipsis,
    ),
  );
}
