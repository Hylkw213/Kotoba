import 'dart:async';

import 'package:flutter/material.dart';

import '../deps.dart';
import '../state/app_state.dart';
import '../theme/tokens.dart';
import '../ui/ui.dart';
import '../widgets/settings_page.dart';
import 'start_screen.dart' show openPairScreen;

/// The paired computer: its name and how the connection is, with Reconnect
/// while there is none. The first row of Settings, where [onTap] opens
/// [ComputerSettingsScreen], and the top of that page.
class ComputerTile extends StatelessWidget {
  const ComputerTile({super.key, required this.app, this.onTap});
  final AppState app;
  final VoidCallback? onTap;

  @override
  Widget build(BuildContext context) => ListTile(
    // The button's own room is part of the gap at the end.
    contentPadding: app.status == ConnStatus.connected
        ? null
        : const EdgeInsetsDirectional.only(start: Space.s7, end: Space.s6),
    leading: const Icon(Icons.computer_rounded),
    title: Text(app.desktop?.name ?? 'Your computer'),
    subtitle: Text(switch (app.status) {
      ConnStatus.connected => 'Connected',
      ConnStatus.connecting => 'Connecting…',
      ConnStatus.searching => 'Looking for your computer…',
      ConnStatus.revoked => 'Removed on your computer',
      ConnStatus.unpaired => 'Not paired',
    }),
    trailing: app.status != ConnStatus.connected
        ? TextButton(
            key: const Key('reconnect'),
            onPressed: app.reconnect,
            child: const Text('Reconnect'),
          )
        : onTap == null
        ? null
        : const Icon(Icons.chevron_right_rounded),
    onTap: onTap,
  );
}

/// Settings > the paired computer: pair again, its fingerprint, forget it.
class ComputerSettingsScreen extends StatelessWidget {
  const ComputerSettingsScreen({super.key});

  Future<void> _forget(BuildContext context, AppState app) async {
    final nav = Navigator.of(context);
    final ok = await showConfirmDialog(
      context,
      title: 'Forget this computer?',
      message:
          'You will need to scan a new QR code to connect again. '
          'Downloaded books stay on this phone.',
      confirmLabel: 'Forget',
      destructive: true,
    );
    if (!ok) return;
    await app.forget();
    // Nothing left to show here.
    if (context.mounted) nav.pop();
  }

  static String _fingerprint(String fp) => fp
      .replaceAllMapped(RegExp(r'.{2}'), (m) => '${m[0]}:')
      .replaceFirst(RegExp(r':$'), '');

  @override
  Widget build(BuildContext context) {
    final app = Deps.of(context).app;
    final t = Theme.of(context);
    return Scaffold(
      appBar: AppBar(title: const Text('Your computer')),
      body: ListenableBuilder(
        listenable: app,
        builder: (context, _) => SettingsColumn(
          children: [
            GroupCard(children: [ComputerTile(app: app)]),
            Padding(
              padding: const EdgeInsets.fromLTRB(
                Space.s7,
                Space.s4,
                Space.s7,
                Space.s9,
              ),
              child: Text(
                'Skip times, rewinding and where books start are the same '
                'on this phone and your computer.',
                style: t.textTheme.bodyMedium?.copyWith(
                  color: t.colorScheme.onSurfaceVariant,
                ),
              ),
            ),
            GroupCard(
              children: [
                ListTile(
                  key: const Key('pair-again'),
                  leading: const Icon(Icons.qr_code_scanner_rounded),
                  title: const Text('Pair again'),
                  subtitle: const Text('Scan a new code from your computer'),
                  trailing: const Icon(Icons.chevron_right_rounded),
                  onTap: () => openPairScreen(context),
                ),
                if (app.desktop?.fp case final fp? when fp.isNotEmpty)
                  ListTile(
                    leading: const Icon(Icons.fingerprint_rounded),
                    title: const Text('Certificate fingerprint'),
                    subtitle: SelectableText(
                      _fingerprint(fp),
                      key: const Key('fingerprint'),
                    ),
                  ),
                ListTile(
                  key: const Key('forget-computer'),
                  leading: Icon(
                    Icons.link_off_rounded,
                    color: t.colorScheme.error,
                  ),
                  title: Text(
                    'Forget this computer',
                    style: TextStyle(color: t.colorScheme.error),
                  ),
                  onTap: () => unawaited(_forget(context, app)),
                ),
              ],
            ),
          ],
        ),
      ),
    );
  }
}
