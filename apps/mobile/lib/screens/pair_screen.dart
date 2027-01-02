import 'dart:async';
import 'dart:math' as math;

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';

import '../deps.dart';
import '../protocol/friendly_error.dart';
import '../protocol/models.dart';
import '../protocol/pair_uri.dart';
import '../state/app_state.dart';
import '../widgets/error_state.dart';
import '../widgets/qr_scanner.dart';
import '../ui/ui.dart';
import '../theme/tokens.dart';

/// Onboarding / re-pair: scan the QR in Kotoba's Phone panel, or paste the
/// `kotoba-pair:` link.
class PairScreen extends StatefulWidget {
  const PairScreen({super.key});
  @override
  State<PairScreen> createState() => _PairScreenState();
}

class _PairScreenState extends State<PairScreen> {
  final _link = TextEditingController();
  bool _busy = false;
  bool _showPaste = false;
  bool _scanning = false;
  bool _cameraFailed = false;
  String? _error;
  String? _waitingFor;

  /// The code in front of the camera that was already tried, until it has been
  /// out of view for a moment. The camera reads it many times a second: tried
  /// each time, an error would vanish at once.
  String? _tried;
  Timer? _outOfView;

  /// What pairs for this page, once it has asked.
  AppState? _app;

  @override
  void dispose() {
    // Back is Cancel too: an attempt that went on would keep the computer this
    // phone has away, and undo a pairing made after it.
    _app?.cancelPairing();
    _outOfView?.cancel();
    _link.dispose();
    super.dispose();
  }

  void _scanned(String code) {
    if (!code.startsWith('kotoba-pair:')) return;
    if (code != _tried) {
      if (_busy) return; // its turn comes when this one is done
      _tried = code;
      _submit(code);
    }
    _outOfView?.cancel();
    _outOfView = Timer(const Duration(seconds: 2), () => _tried = null);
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
    final app = _app = Deps.of(context).app;
    final nav = Navigator.of(context);
    setState(() => _waitingFor = uri.name);
    try {
      await app.pair(uri);
      if (mounted && nav.canPop()) nav.pop();
    } on ApiException catch (e) {
      if (mounted) {
        setState(
          () => _error = e.unauthorized
              ? 'The pairing code was refused. Tap "Pair a new phone" again in Kotoba and rescan.'
              : pairFailedText,
        );
      }
    } on PairCancelled {
      // The user backed out. The camera stops too, or the code in front of
      // it would start this again.
      if (mounted) setState(() => _scanning = false);
      _tried = null;
    } on TimeoutException catch (e) {
      if (mounted) setState(() => _error = e.message);
    } on StateError catch (e) {
      if (mounted) setState(() => _error = e.message);
    } catch (e) {
      if (mounted) setState(() => _error = pairFailedText);
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  Widget _scannerView() => QrScanner(
    onCode: _scanned,
    // Hide the bottom toggle: the error state has the paste-link action
    // itself.
    onFailing: (failing) => setState(() => _cameraFailed = failing),
    failure: (f) => cameraErrorState(
      f,
      () => setState(() => _showPaste = true),
      onOpenSettings: openAppSettings,
    ),
  );

  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context);
    return Scaffold(
      appBar: AppBar(),
      // Centred on the screen (DESIGN.md), in a column no wider than 600 so
      // it reads well on a tablet or in landscape; scrolls when it doesn't fit.
      body: SafeArea(
        child: LayoutBuilder(
          builder: (context, box) => SingleChildScrollView(
            padding: const EdgeInsets.all(Space.s7),
            child: ConstrainedBox(
              constraints: BoxConstraints(
                minHeight: math.max(0, box.maxHeight - 32),
              ),
              child: Center(
                child: ConstrainedBox(
                  constraints: const BoxConstraints(maxWidth: 600),
                  child: Column(
                    mainAxisSize: MainAxisSize.min,
                    crossAxisAlignment: CrossAxisAlignment.stretch,
                    children: [
                      Center(
                        child: Icon(
                          Icons.qr_code_scanner_rounded,
                          size: 64,
                          color: t.colorScheme.onSurfaceVariant,
                        ),
                      ),
                      const SizedBox(height: Space.s7),
                      Text(
                        'Pair with Kotoba on your computer',
                        style: t.textTheme.headlineSmall,
                        textAlign: TextAlign.center,
                      ),
                      const SizedBox(height: Space.s7),
                      for (final (i, step) in const [
                        'Open Kotoba on your computer.',
                        'Go to the Phone panel and choose "Pair a new phone".',
                        'Scan the QR code with this phone.',
                      ].indexed)
                        Padding(
                          padding: const EdgeInsets.symmetric(
                            vertical: Space.s2,
                          ),
                          child: Row(
                            crossAxisAlignment: CrossAxisAlignment.start,
                            children: [
                              SizedBox(
                                width: 28,
                                child: Text(
                                  '${i + 1}.',
                                  style: t.textTheme.bodyLarge?.copyWith(
                                    color: t.colorScheme.onSurfaceVariant,
                                  ),
                                ),
                              ),
                              Expanded(
                                child: Text(step, style: t.textTheme.bodyLarge),
                              ),
                            ],
                          ),
                        ),
                      const SizedBox(height: Space.s7),
                      if (!_showPaste && !_scanning)
                        FilledButton.icon(
                          key: const Key('scan-code'),
                          onPressed: () => setState(() => _scanning = true),
                          icon: const Icon(Icons.qr_code_scanner_rounded),
                          label: const Text('Scan code'),
                        ),
                      if (!_showPaste && _scanning)
                        Center(
                          child: ConstrainedBox(
                            constraints: const BoxConstraints(maxWidth: 360),
                            child: AspectRatio(
                              aspectRatio: 1,
                              child: ClipRRect(
                                borderRadius: BorderRadius.circular(Radii.xl),
                                child: _scannerView(),
                              ),
                            ),
                          ),
                        ),
                      if (_busy) ...[
                        const SizedBox(height: Space.s7),
                        const ProgressLine(
                          value: null,
                          size: ProgressSize.task,
                        ),
                        const SizedBox(height: Space.s2),
                        Semantics(
                          liveRegion: true,
                          child: Text(
                            'Looking for ${_waitingFor ?? 'your computer'}… keep Kotoba open on your computer',
                          ),
                        ),
                        TextButton(
                          onPressed: () => Deps.of(context).app.cancelPairing(),
                          child: const Text('Cancel'),
                        ),
                      ],
                      if (_error != null) ...[
                        const SizedBox(height: Space.s6),
                        Semantics(
                          liveRegion: true,
                          child: Text(
                            _error!,
                            key: const Key('pair-error'),
                            style: TextStyle(color: t.colorScheme.error),
                          ),
                        ),
                      ],
                      const SizedBox(height: Space.s6),
                      if (!_cameraFailed || _showPaste)
                        TextButton.icon(
                          key: const Key('toggle-paste'),
                          onPressed: () => setState(() {
                            _showPaste = !_showPaste;
                            // A new scanner, which reports for itself.
                            _cameraFailed = false;
                            _tried = null;
                          }),
                          icon: Icon(
                            _showPaste
                                ? Icons.qr_code_scanner_rounded
                                : Icons.link_rounded,
                          ),
                          label: Text(
                            _showPaste
                                ? 'Scan QR instead'
                                : 'Paste link instead',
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
                        const SizedBox(height: Space.s4),
                        FilledButton(
                          onPressed: _busy ? null : () => _submit(_link.text),
                          child: const Text('Pair'),
                        ),
                      ],
                    ],
                  ),
                ),
              ),
            ),
          ),
        ),
      ),
    );
  }
}

/// Plain-language camera failure, with the paste-link action.
@visibleForTesting
Widget cameraErrorState(
  CameraFailure failure,
  VoidCallback onPasteLink, {
  VoidCallback? onOpenSettings,
}) {
  final denied = failure == CameraFailure.denied;
  return ErrorState(
    icon: Icons.no_photography_outlined,
    actionLabel: denied && onOpenSettings != null ? 'Open settings' : null,
    onAction: onOpenSettings,
    title: denied ? 'Camera access is off' : 'Camera unavailable',
    message: denied
        ? 'Allow camera access in Android settings to scan the code, or paste the link instead.'
        : "Paste the link from Kotoba's Phone panel instead.",
    secondaryLabel: 'Paste link instead',
    onSecondary: onPasteLink,
  );
}

/// Opens this app's Android settings page (camera permission lives there).
/// Needs the `openAppSettings` handler on the `platform` channel in
/// MainActivity.kt; a missing handler is ignored.
@visibleForTesting
Future<void> openAppSettings() async {
  try {
    await const MethodChannel(
      'app.kotoba.companion/platform',
    ).invokeMethod<void>('openAppSettings');
  } catch (_) {}
}
