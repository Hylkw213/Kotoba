import 'dart:async';

import 'package:flutter/material.dart';
import 'package:mobile_scanner/mobile_scanner.dart';

import '../app.dart';
import '../protocol/models.dart';
import '../protocol/pair_uri.dart';
import '../state/app_state.dart';

/// Onboarding / re-pair: scan the QR in Kotoba's Phone panel, or paste the
/// `kotoba-pair:` link.
class PairScreen extends StatefulWidget {
  const PairScreen({super.key});
  @override
  State<PairScreen> createState() => _PairScreenState();
}

class _PairScreenState extends State<PairScreen> {
  final _link = TextEditingController();
  final _scanner = MobileScannerController(
    formats: const [BarcodeFormat.qrCode],
  );
  bool _busy = false;
  bool _showPaste = false;
  String? _error;
  String? _waitingFor;

  @override
  void dispose() {
    _scanner.dispose();
    _link.dispose();
    super.dispose();
  }

  Future<void> _submit(String raw) async {
    if (_busy) return;
    final PairUri uri;
    try {
      uri = PairUri.parse(raw);
    } on FormatException catch (e) {
      setState(() => _error = e.message);
      return;
    }
    setState(() {
      _busy = true;
      _error = null;
    });
    final deps = Deps.of(context);
    final nav = Navigator.of(context);
    setState(() => _waitingFor = uri.name);
    try {
      await deps.app.pair(uri);
      if (mounted && nav.canPop()) nav.pop();
    } on ApiException catch (e) {
      if (mounted) {
        setState(
          () => _error = e.unauthorized
              ? 'The pairing code was refused. Tap "Pair a new phone" again in Kotoba and rescan.'
              : 'Your computer returned an error (${e.status})',
        );
      }
    } on PairCancelled {
      // The user backed out.
    } on TimeoutException catch (e) {
      if (mounted) setState(() => _error = e.message);
    } on StateError catch (e) {
      if (mounted) setState(() => _error = e.message);
    } catch (e) {
      if (mounted) setState(() => _error = '$e');
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context);
    return Scaffold(
      appBar: AppBar(title: const Text('Pair with Kotoba')),
      body: SafeArea(
        child: ListView(
          padding: const EdgeInsets.all(16),
          children: [
            Text(
              'On your computer open Kotoba, go to the Phone panel and choose '
              '"Pair a new phone". Then scan the QR code.',
              style: t.textTheme.bodyLarge,
            ),
            const SizedBox(height: 16),
            if (!_showPaste)
              AspectRatio(
                aspectRatio: 1,
                child: ClipRRect(
                  borderRadius: BorderRadius.circular(20),
                  child: MobileScanner(
                    controller: _scanner,
                    onDetect: (cap) {
                      for (final b in cap.barcodes) {
                        final v = b.rawValue;
                        if (v != null && v.startsWith('kotoba-pair:')) {
                          _submit(v);
                          break;
                        }
                      }
                    },
                    errorBuilder: (context, e) => Center(
                      child: Padding(
                        padding: const EdgeInsets.all(24),
                        child: Text(
                          'Camera unavailable (${e.errorCode.name}). '
                          'Use "Paste link" instead.',
                          textAlign: TextAlign.center,
                        ),
                      ),
                    ),
                  ),
                ),
              ),
            if (_busy) ...[
              const SizedBox(height: 16),
              const LinearProgressIndicator(),
              const SizedBox(height: 4),
              Text(
                'Looking for ${_waitingFor ?? 'your computer'}… keep Kotoba open on your computer',
              ),
              TextButton(
                onPressed: () => Deps.of(context).app.cancelPairing(),
                child: const Text('Cancel'),
              ),
            ],
            if (_error != null) ...[
              const SizedBox(height: 12),
              Text(_error!, style: TextStyle(color: t.colorScheme.error)),
            ],
            const SizedBox(height: 12),
            TextButton.icon(
              onPressed: () => setState(() => _showPaste = !_showPaste),
              icon: Icon(_showPaste ? Icons.qr_code_scanner : Icons.link),
              label: Text(
                _showPaste ? 'Scan QR instead' : 'Paste link instead',
              ),
            ),
            if (_showPaste) ...[
              TextField(
                controller: _link,
                minLines: 2,
                maxLines: 4,
                decoration: const InputDecoration(
                  border: OutlineInputBorder(),
                  hintText: 'kotoba-pair:?v=2&id=…',
                ),
              ),
              const SizedBox(height: 8),
              FilledButton(
                onPressed: _busy ? null : () => _submit(_link.text),
                child: const Text('Pair'),
              ),
            ],
          ],
        ),
      ),
    );
  }
}
