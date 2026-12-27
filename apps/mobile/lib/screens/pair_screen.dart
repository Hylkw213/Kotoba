import 'dart:async';
import 'dart:math' as math;

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:mobile_scanner/mobile_scanner.dart';

import '../app.dart';
import '../protocol/friendly_error.dart';
import '../protocol/models.dart';
import '../protocol/pair_uri.dart';
import '../protocol/server_address.dart';
import '../protocol/server_finder.dart';
import '../state/app_state.dart';
import '../widgets/error_state.dart';
import 'sign_in_screen.dart';

/// Onboarding / re-pair: sign in on an always-on server ([SignInScreen]), or
/// pair with the desktop app: scan the QR in its Phone panel, or paste the
/// `kotoba-pair:` link.
class PairScreen extends StatefulWidget {
  const PairScreen({super.key, this.finder, this.ask = ServerFinder.ask});

  /// Test seam; the screen makes and closes its own otherwise.
  final ServerFinder? finder;

  /// Test seam.
  final Future<ServerInfo> Function(ServerAddress address) ask;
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
  bool _scanning = false;
  bool _cameraFailed = false;
  String? _error;
  String? _waitingFor; // the computer's name
  ServerAddress? _asking;
  late final _finder = widget.finder ?? ServerFinder();

  @override
  void initState() {
    super.initState();
    unawaited(_finder.start());
  }

  Future<void> _signIn([ServerInfo? server]) async {
    final nav = Navigator.of(context);
    final done = await nav.push(
      MaterialPageRoute<bool>(builder: (_) => SignInScreen(server: server)),
    );
    if ((done ?? false) && mounted && nav.canPop()) nav.pop();
  }

  /// The code on a server's own page only says where it is.
  Future<void> _askThenSignIn(ServerAddress address) async {
    setState(() {
      _busy = true;
      _error = null;
      _asking = address;
    });
    ServerInfo? server;
    try {
      server = await widget.ask(address);
    } catch (_) {
      if (mounted) {
        setState(
          () => _error =
              "Can't reach the server at $address. Check that this phone is "
              'on the same network.',
        );
      }
    }
    if (!mounted) return;
    setState(() {
      _busy = false;
      _scanning = false;
      _asking = null;
    });
    if (server != null) await _signIn(server);
  }

  @override
  void dispose() {
    if (widget.finder == null) unawaited(_finder.close());
    _scanner.dispose();
    _link.dispose();
    super.dispose();
  }

  Future<void> _submit(String raw) async {
    if (_busy) return;
    final server = ServerAddress.fromCode(raw);
    if (server != null) return _askThenSignIn(server);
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
              : pairFailedText,
        );
      }
    } on PairCancelled {
      // The user backed out.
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

  Widget _scannerView() => MobileScanner(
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
    errorBuilder: (context, e) {
      // Hide the bottom toggle: the error state has the paste-link action
      // itself.
      if (!_cameraFailed) {
        WidgetsBinding.instance.addPostFrameCallback((_) {
          if (mounted) setState(() => _cameraFailed = true);
        });
      }
      return cameraErrorState(
        e.errorCode,
        () => setState(() => _showPaste = true),
        onOpenSettings: openAppSettings,
      );
    },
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
            padding: const EdgeInsets.all(16),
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
                      StreamBuilder(
                        stream: _finder.changes,
                        builder: (context, _) => _Servers(
                          _finder.servers,
                          onTap: _busy ? null : _signIn,
                        ),
                      ),
                      const SizedBox(height: 48),
                      Center(
                        child: Icon(
                          Icons.qr_code_scanner_rounded,
                          size: 64,
                          color: t.colorScheme.onSurfaceVariant,
                        ),
                      ),
                      const SizedBox(height: 16),
                      Text(
                        'Pair with Kotoba on your computer',
                        style: t.textTheme.headlineSmall,
                        textAlign: TextAlign.center,
                      ),
                      const SizedBox(height: 16),
                      for (final (i, step) in const [
                        'Open Kotoba on your computer.',
                        'Go to the Phone panel and choose "Pair a new phone".',
                        'Scan the QR code with this phone.',
                      ].indexed)
                        Padding(
                          padding: const EdgeInsets.symmetric(vertical: 4),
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
                      const SizedBox(height: 16),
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
                                borderRadius: BorderRadius.circular(28),
                                child: _scannerView(),
                              ),
                            ),
                          ),
                        ),
                      if (_busy) ...[
                        const SizedBox(height: 16),
                        const LinearProgressIndicator(minHeight: 4),
                        const SizedBox(height: 4),
                        Semantics(
                          liveRegion: true,
                          child: Text(
                            _asking != null
                                ? 'Looking for the server at $_asking…'
                                : 'Looking for ${_waitingFor ?? 'your computer'}… keep Kotoba open on your computer',
                          ),
                        ),
                        TextButton(
                          onPressed: () => Deps.of(context).app.cancelPairing(),
                          child: const Text('Cancel'),
                        ),
                      ],
                      if (_error != null) ...[
                        const SizedBox(height: 12),
                        Semantics(
                          liveRegion: true,
                          child: Text(
                            _error!,
                            key: const Key('pair-error'),
                            style: TextStyle(color: t.colorScheme.error),
                          ),
                        ),
                      ],
                      const SizedBox(height: 12),
                      if (!_cameraFailed || _showPaste)
                        TextButton.icon(
                          key: const Key('toggle-paste'),
                          onPressed: () =>
                              setState(() => _showPaste = !_showPaste),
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
                        const SizedBox(height: 8),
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

/// The always-on servers on this network, and a way to one that isn't.
class _Servers extends StatelessWidget {
  const _Servers(this.servers, {required this.onTap});
  final List<ServerInfo> servers;
  final void Function([ServerInfo? server])? onTap;

  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context);
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        Text(
          'Connect to a Kotoba server',
          style: t.textTheme.headlineSmall,
          textAlign: TextAlign.center,
        ),
        const SizedBox(height: 8),
        Semantics(
          liveRegion: true,
          child: Text(
            servers.isEmpty
                ? 'Looking for one on this network…'
                : 'Found on this network:',
            style: t.textTheme.bodyMedium?.copyWith(
              color: t.colorScheme.onSurfaceVariant,
            ),
            textAlign: TextAlign.center,
          ),
        ),
        for (final s in servers)
          Padding(
            padding: const EdgeInsets.only(top: 12),
            child: FilledButton.icon(
              key: Key('server-${s.address}'),
              onPressed: onTap == null ? null : () => onTap!(s),
              icon: const Icon(Icons.dns_rounded),
              label: Text(
                '${s.name} (${s.address})',
                overflow: TextOverflow.ellipsis,
              ),
            ),
          ),
        const SizedBox(height: 8),
        TextButton(
          key: const Key('enter-address'),
          onPressed: onTap == null ? null : () => onTap!(),
          child: const Text('Enter an address instead'),
        ),
      ],
    );
  }
}

/// Plain-language camera failure, with the paste-link action.
@visibleForTesting
Widget cameraErrorState(
  MobileScannerErrorCode code,
  VoidCallback onPasteLink, {
  VoidCallback? onOpenSettings,
}) {
  final denied = code == MobileScannerErrorCode.permissionDenied;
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
