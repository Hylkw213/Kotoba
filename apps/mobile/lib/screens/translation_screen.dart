import 'dart:async';

import 'package:flutter/material.dart';

import '../app.dart';
import '../logic/download_text.dart' show formatBytes;
import '../logic/prepare_estimate.dart' show languageChoices, languageName;
import '../protocol/learning.dart' show primaryLanguage;
import '../protocol/models.dart';
import '../state/phone_translation.dart';
import '../translate/model_store.dart';
import '../translate/models.dart';
import '../ui/ui.dart';
import '../widgets/translation_model_card.dart';

/// Settings > Translation, and with [book] "Translate on this phone": which
/// model translates, into which language, and what that takes.
class TranslationScreen extends StatefulWidget {
  const TranslationScreen({super.key, required this.translation, this.book});
  final PhoneTranslation translation;
  final DocSummary? book;

  @override
  State<TranslationScreen> createState() => _TranslationScreenState();
}

class _TranslationScreenState extends State<TranslationScreen> {
  PhoneTranslation get _t => widget.translation;
  late BookTranslation? _now = widget.book == null
      ? null
      : _t.of(widget.book!.id);
  late TranslationModel _model = _now?.model ?? _t.model;
  late String _to = _now?.to ?? _t.to;
  late String? _from = _now?.from ?? _known(widget.book?.language);
  late bool _whole = _now?.whole ?? false;
  String? _error;
  bool _busy = false;

  /// A book's own tag; null when it names no language we know.
  static String? _known(String? tag) =>
      tag == null || languageName(tag) == tag ? null : tag;

  @override
  void initState() {
    super.initState();
    unawaited(_t.load());
  }

  List<ModelPack>? _packs(TranslationModel m) =>
      _from == null ? null : _t.catalog?.packs(m, _from!, _to);

  /// The book is in the language it would be translated into.
  bool get _already =>
      _from != null && primaryLanguage(_from) == primaryLanguage(_to);

  static String _direction(ModelPack k) => k.from == null
      ? 'All languages'
      : '${languageName(k.from!)} to ${languageName(k.to!)}';

  int _missing(List<ModelPack> packs) => packs.fold(
    0,
    (n, k) => _t.store.has(k) ? n : n + k.bytes - _t.store.bytesOf(k),
  );

  Future<bool> _fetch(List<ModelPack> packs) async {
    final bytes = _missing(packs);
    final free = _t.free;
    if (free != null && bytes + 200e6 > free) {
      setState(
        () => _error =
            'It needs ${formatBytes(bytes)} and this phone has '
            '${formatBytes(free)} free. Make some space first.',
      );
      return false;
    }
    if (bytes > 200e6) {
      final ok = await showConfirmDialog(
        context,
        title: 'Download ${formatBytes(bytes)}?',
        message:
            'Wi-Fi is best for this. Keep Kotoba open while it downloads. If '
            'it stops, you can continue where it left off.',
        confirmLabel: 'Download',
      );
      if (!ok || !mounted) return false;
    }
    setState(() {
      _busy = true;
      _error = null;
    });
    try {
      return await _t.download(packs);
    } on ModelDownloadFailed catch (e) {
      if (mounted) setState(() => _error = e.message);
      return false;
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  Future<void> _delete(ModelPack k) async {
    final ok = await showConfirmDialog(
      context,
      title: 'Delete this model?',
      message:
          'This frees ${formatBytes(_t.store.bytesOf(k))}. What it has '
          'translated stays in your books.',
      confirmLabel: 'Delete',
      destructive: true,
    );
    if (ok) await _t.delete(k);
  }

  Future<void> _start() async {
    final book = widget.book!, packs = _packs(_model)!;
    if (!packs.every(_t.store.has) && !await _fetch(packs)) return;
    await _t.setModel(_model);
    await _t.setTo(_to);
    final t = BookTranslation(
      model: _model,
      from: _from!,
      to: _to,
      whole: _whole,
    );
    await _t.translate(book.id, t);
    if (mounted) setState(() => _now = t);
  }

  Future<void> _remove() async {
    final ok = await showConfirmDialog(
      context,
      title: 'Remove the translation?',
      message: 'What was translated of this book is deleted from this phone.',
      confirmLabel: 'Remove',
      destructive: true,
    );
    if (!ok) return;
    await _t.remove(widget.book!.id);
    if (mounted) setState(() => _now = null);
  }

  String _download(TranslationModel m) {
    if (widget.book == null && m == TranslationModel.firefox) {
      return 'About 20 to 50 MB for each language, when you first translate '
          'a book from or into it';
    }
    final packs = widget.book == null ? [TranslationCatalog.hymt] : _packs(m);
    if (_from == null && widget.book != null) return 'Choose a language first';
    if (_already) return 'Choose another language first';
    if (packs == null) return "Doesn't translate between these languages";
    final all = packs.fold(0, (n, k) => n + k.bytes);
    final via = packs.length > 1 ? ', through English' : '';
    return _missing(packs) == 0
        ? '${formatBytes(all)}$via, already here'
        : '${formatBytes(all)}$via';
  }

  Widget? _footer(TranslationModel m) {
    final store = _t.store;
    final packs = [
      for (final k in _t.catalog?.all(m) ?? const <ModelPack>[])
        if (store.bytesOf(k) > 0 || store.progress.containsKey(k.id)) k,
    ];
    final offer =
        widget.book == null &&
        m == TranslationModel.hymt &&
        packs.isEmpty &&
        _t.fit(m) != MemoryFit.tooLittle;
    if (packs.isEmpty && !offer) return null;
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        const SizedBox(height: 8),
        if (offer)
          Align(
            alignment: Alignment.centerLeft,
            child: OutlinedButton(
              key: const Key('translation-download'),
              onPressed: _busy ? null : () => _fetch([TranslationCatalog.hymt]),
              child: Text(
                'Download ${formatBytes(TranslationCatalog.hymt.bytes)}',
              ),
            ),
          ),
        for (final k in packs)
          if (store.progress[k.id] case final v?)
            Row(
              children: [
                Expanded(
                  child: TaskProgress(
                    label: k.from == null
                        ? 'Downloading…'
                        : 'Downloading ${_direction(k)}…',
                    fraction: v,
                  ),
                ),
                TextButton(
                  onPressed: () => store.stop(k),
                  child: const Text('Stop'),
                ),
              ],
            )
          else
            Row(
              children: [
                Expanded(
                  child: Text(
                    '${_direction(k)} · ${formatBytes(store.bytesOf(k))}'
                    '${store.has(k) ? '' : ' (not complete)'}',
                  ),
                ),
                if (!store.has(k) && widget.book == null)
                  TextButton(
                    onPressed: _busy ? null : () => _fetch([k]),
                    child: const Text('Continue'),
                  ),
                IconButton(
                  key: Key('translation-delete-${k.id}'),
                  tooltip: 'Delete ${k.from == null ? m.label : _direction(k)}',
                  onPressed: () => _delete(k),
                  icon: const Icon(Icons.delete_outline_rounded),
                ),
              ],
            ),
      ],
    );
  }

  Widget _language(
    Key key,
    String title,
    String? value,
    ValueChanged<String> onChanged,
  ) => ListTile(
    contentPadding: const EdgeInsets.symmetric(horizontal: 24),
    title: Text(title),
    trailing: DropdownButton<String>(
      key: key,
      value: value,
      hint: const Text('Choose'),
      onChanged: _busy ? null : (v) => setState(() => onChanged(v!)),
      items: [
        for (final l in {
          ...languageChoices([value]),
          ?value,
        })
          DropdownMenuItem(value: l, child: Text(languageName(l))),
      ],
    ),
  );

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final book = widget.book;
    Widget note(String text, {Key? key, bool error = false}) => Padding(
      key: key,
      padding: const EdgeInsets.fromLTRB(24, 8, 24, 8),
      child: Text(
        text,
        style: theme.textTheme.bodyMedium?.copyWith(
          color: error
              ? theme.colorScheme.error
              : theme.colorScheme.onSurfaceVariant,
        ),
      ),
    );
    return Scaffold(
      appBar: AppBar(
        title: Text(book == null ? 'Translation' : 'Translate on this phone'),
      ),
      body: ListenableBuilder(
        listenable: _t,
        builder: (context, _) {
          final catalog = _t.catalog;
          if (catalog == null) {
            return const Center(child: CircularProgressIndicator());
          }
          final packs = _packs(_model);
          final missing = packs == null ? 0 : _missing(packs);
          final same =
              _now != null &&
              _now!.model == _model &&
              _now!.to == _to &&
              _now!.from == _from &&
              _now!.whole == _whole;
          final going = book != null && _t.active == book.id;
          return Column(
            crossAxisAlignment: CrossAxisAlignment.stretch,
            children: [
              Expanded(
                child: ListView(
                  padding: const EdgeInsets.only(bottom: 24),
                  children: [
                    note(
                      book == null
                          ? 'This phone can translate the books you added on '
                                'it by itself. Nothing of a book is sent '
                                'anywhere; only the model is downloaded.'
                          : book.title,
                    ),
                    if (!_t.available)
                      note(
                        "This phone can't run the translation models.",
                        error: true,
                      ),
                    if (going) ...[
                      Padding(
                        padding: const EdgeInsets.fromLTRB(24, 8, 24, 8),
                        child: TaskProgress(
                          key: const Key('translation-progress'),
                          label:
                              '${_t.working ? 'Translating' : 'Translated'}: '
                              '${_t.done} of ${_t.total} sentences,',
                          fraction: _t.total == 0 ? 0 : _t.done / _t.total,
                        ),
                      ),
                      if (_t.error case final e?) ...[
                        note(e, error: true),
                        Align(
                          alignment: Alignment.centerLeft,
                          child: Padding(
                            padding: const EdgeInsets.only(left: 12),
                            child: TextButton(
                              onPressed: _t.retry,
                              child: const Text('Try again'),
                            ),
                          ),
                        ),
                      ] else if (!_t.working &&
                          _t.of(book.id)?.whole == false &&
                          _t.done < _t.total)
                        note(
                          'It is far enough ahead of you, and continues as '
                          'you read.',
                        ),
                    ],
                    if (book != null)
                      _language(
                        const Key('translation-from'),
                        'The book is in',
                        _from,
                        (l) => _from = l,
                      ),
                    _language(
                      const Key('translation-to'),
                      'Translate into',
                      _to,
                      (l) {
                        _to = l;
                        if (book == null) unawaited(_t.setTo(l));
                      },
                    ),
                    if (book != null && _already)
                      note(
                        'This book is in ${languageName(_from!)} already. '
                        'Choose another language to translate into.',
                        key: const Key('translation-already'),
                      ),
                    Padding(
                      padding: const EdgeInsets.fromLTRB(24, 16, 24, 4),
                      child: Semantics(
                        header: true,
                        child: Text(
                          'Model',
                          style: theme.textTheme.labelLarge?.copyWith(
                            color: theme.colorScheme.primary,
                          ),
                        ),
                      ),
                    ),
                    note(
                      [
                        'Models use ${formatBytes(_t.totalBytes)}',
                        if (_t.free case final f?) '${formatBytes(f)} free',
                      ].join(' · '),
                      key: const Key('translation-storage'),
                    ),
                    RadioGroup<TranslationModel>(
                      groupValue: _model,
                      onChanged: (m) {
                        if (m == null || _busy) return;
                        setState(() {
                          _model = m;
                          _error = null;
                        });
                        if (book == null) unawaited(_t.setModel(m));
                      },
                      child: Column(
                        children: [
                          for (final m in TranslationModel.values)
                            TranslationModelCard(
                              model: m,
                              fit: _t.fit(m),
                              phoneMemory: _t.memory,
                              download: _download(m),
                              onPhone: _t.bytesOf(m),
                              languages: m == TranslationModel.firefox
                                  ? '${catalog.languageCount(m)}. Between two '
                                        'others it goes through English'
                                  : '${catalog.languageCount(m)}',
                              speed: _t.speedOf(m),
                              enabled: !_busy,
                              footer: _footer(m),
                            ),
                        ],
                      ),
                    ),
                    if (book != null)
                      SwitchListTile(
                        key: const Key('translation-whole'),
                        contentPadding: const EdgeInsets.symmetric(
                          horizontal: 24,
                        ),
                        title: const Text('Translate the whole book now'),
                        subtitle: const Text(
                          'Otherwise it stays a few pages ahead of you, '
                          'which saves battery',
                        ),
                        value: _whole,
                        onChanged: _busy
                            ? null
                            : (v) => setState(() => _whole = v),
                      ),
                    if (_now != null)
                      Align(
                        alignment: Alignment.centerLeft,
                        child: Padding(
                          padding: const EdgeInsets.only(left: 12),
                          child: DangerTextButton(
                            key: const Key('translation-remove'),
                            onPressed: _remove,
                            child: const Text('Remove the translation'),
                          ),
                        ),
                      ),
                  ],
                ),
              ),
              if (_error case final e?) note(e, error: true),
              if (book != null && !(same && going))
                Padding(
                  padding: const EdgeInsets.fromLTRB(16, 8, 16, 16),
                  child: FilledButton(
                    key: const Key('translation-start'),
                    onPressed:
                        _busy ||
                            // Asked for on another screen.
                            (packs?.any(
                                  (k) => _t.store.progress.containsKey(k.id),
                                ) ??
                                false) ||
                            packs == null ||
                            !_t.available ||
                            _t.fit(_model) == MemoryFit.tooLittle
                        ? null
                        : _start,
                    child: Text(
                      missing > 0
                          ? 'Download ${formatBytes(missing)} and translate'
                          : 'Translate',
                    ),
                  ),
                ),
            ],
          );
        },
      ),
    );
  }
}

/// The row in Settings.
class TranslationSettingTile extends StatelessWidget {
  const TranslationSettingTile({super.key, required this.translation});
  final PhoneTranslation translation;

  @override
  Widget build(BuildContext context) => ListenableBuilder(
    listenable: translation,
    builder: (context, _) {
      final bytes = translation.totalBytes;
      return ListTile(
        key: const Key('translation-setting'),
        title: const Text('Translation on this phone'),
        subtitle: Text(
          '${translation.model.label} · '
          '${bytes == 0 ? 'nothing downloaded' : formatBytes(bytes)}',
        ),
        trailing: const Icon(Icons.chevron_right_rounded),
        onTap: () => openTranslation(context),
      );
    },
  );
}

Future<void> openTranslation(BuildContext context, {DocSummary? book}) async {
  final t = Deps.of(context).translation;
  if (t == null) return;
  await Navigator.of(context).push(
    MaterialPageRoute<void>(
      builder: (_) => TranslationScreen(translation: t, book: book),
    ),
  );
}
