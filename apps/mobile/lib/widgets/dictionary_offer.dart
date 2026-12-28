import 'dart:async';

import 'package:flutter/material.dart';

import '../logic/learning_pair.dart' show sizeText;
import '../logic/prepare_estimate.dart' show languageName;
import '../protocol/kotoba_api.dart';
import '../protocol/learning.dart' show DictionaryChoice;
import '../protocol/models.dart' show ApiException;
import '../ui/ui.dart';
import '../theme/tokens.dart';

/// Gets the dictionary that explains [language]'s words, on the computer:
/// its size, a button, then how far it is. Nothing once it is there.
class DictionaryOffer extends StatefulWidget {
  const DictionaryOffer({
    super.key,
    required this.language,
    required this.api,
    this.onInstalled,
    this.fallback,
    this.atOnce = false,
    this.pollEvery = const Duration(seconds: 2),
  });
  final String language;

  /// Null while the computer is out of reach.
  final KotobaApi? Function() api;

  /// It wasn't there at first, and is now. With [atOnce] whoever shows this
  /// has just seen that it isn't there, so also when it is by now.
  final VoidCallback? onInstalled;

  /// Gets it without being asked, for somebody who wants to know what a word
  /// means; not again when that failed.
  final bool atOnce;

  /// Shown instead when there is no dictionary to offer.
  final Widget? fallback;
  final Duration pollEvery;

  @override
  State<DictionaryOffer> createState() => _DictionaryOfferState();
}

class _DictionaryOfferState extends State<DictionaryOffer> {
  DictionaryChoice? _choice;

  /// The computer has been asked (it may know no dictionary).
  bool _asked = false;

  /// Getting it: percent, 0 until the computer says so; null when not.
  double? _getting;
  bool _starting = false;
  String? _error;
  Timer? _timer;

  @override
  void initState() {
    super.initState();
    unawaited(_tick());
  }

  @override
  void dispose() {
    _timer?.cancel();
    super.dispose();
  }

  Future<void> _tick() async {
    _timer?.cancel();
    final api = widget.api();
    if (api != null) {
      try {
        final had = _choice != null;
        final d = await api.dictionaryFor(widget.language);
        final p = d == null || d.installed
            ? null
            : await api.dictionaryProgress(widget.language, d.language);
        if (!mounted) return;
        setState(() {
          _asked = true;
          _choice = d;
          _getting = p?.percent;
          _error = p?.error;
        });
        if (!had &&
            widget.atOnce &&
            d != null &&
            !d.installed &&
            p?.percent == null &&
            (p?.error == null || p!.error!.contains('downloaded again'))) {
          return await _get(d);
        }
        if ((had || widget.atOnce) && (d?.installed ?? false)) {
          widget.onInstalled?.call();
        }
      } on ApiException {
        // An older desktop: it can only be had there.
        if (mounted) setState(() => _asked = true);
      } catch (_) {
        // Out of reach for now: asked again below.
      }
    }
    if (!mounted) return;
    if (!_asked || _getting != null) {
      _timer = Timer(widget.pollEvery, () => unawaited(_tick()));
    }
  }

  Future<void> _get(DictionaryChoice d) async {
    setState(() {
      _starting = true;
      _error = null;
    });
    String? error;
    try {
      final api = widget.api();
      if (api == null) throw const _OutOfReach();
      await api.installDictionary(widget.language, d.language);
    } catch (_) {
      error = "Couldn't reach your computer. Check that Kotoba is open.";
    }
    if (!mounted) return;
    setState(() => _starting = false);
    if (error != null) return setState(() => _error = error);
    await _tick();
  }

  @override
  Widget build(BuildContext context) {
    final d = _choice;
    if (d == null) {
      return _asked
          ? widget.fallback ?? const SizedBox.shrink()
          : const SizedBox.shrink();
    }
    if (d.installed) return const SizedBox.shrink();
    if (_getting case final p?) {
      return TaskProgress(
        label: 'Getting the dictionary',
        fraction: p > 0 ? p / 100 : null,
      );
    }
    final theme = Theme.of(context);
    final cs = theme.colorScheme;
    final small = theme.textTheme.bodyMedium;
    final size = d.sizeMb == null ? '' : ', ${sizeText(d.sizeMb!)}';
    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        Text(
          'For that your computer needs the ${languageName(widget.language)}–'
          '${languageName(d.language)} dictionary: ${d.name}$size.',
          style: small?.copyWith(color: cs.onSurfaceVariant),
        ),
        if (_error case final e?)
          Text(e, style: small?.copyWith(color: cs.error)),
        const SizedBox(height: Space.s4),
        OutlinedButton.icon(
          key: const Key('get-dictionary'),
          onPressed: _starting ? null : () => unawaited(_get(d)),
          icon: const Icon(Icons.download_rounded),
          label: const Text('Get the dictionary'),
        ),
      ],
    );
  }
}

class _OutOfReach implements Exception {
  const _OutOfReach();
}
