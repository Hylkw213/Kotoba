import 'package:flutter/material.dart';

import '../app.dart';
import '../app_info.dart';
import '../widgets/connection_banner.dart';
import 'book_screen.dart' show formatBytes;
import '../state/app_state.dart';
import 'pair_screen.dart';

class SettingsScreen extends StatelessWidget {
  const SettingsScreen({super.key});

  @override
  Widget build(BuildContext context) {
    final deps = Deps.of(context);
    final app = deps.app;
    return Scaffold(
      appBar: AppBar(
        title: const Text('Settings'),
        actions: const [ConnectionDot()],
      ),
      body: ListenableBuilder(
        listenable: Listenable.merge([app, deps.downloads]),
        builder: (context, _) {
          final d = app.desktop;
          final fp = d?.fp ?? '';
          return ListView(
            children: [
              ListTile(
                title: const Text('Paired computer'),
                subtitle: Text(d?.name ?? 'None'),
              ),
              ListTile(
                title: const Text('Status'),
                subtitle: Text(switch (app.status) {
                  ConnStatus.connected => 'Connected',
                  ConnStatus.connecting => 'Connecting…',
                  ConnStatus.searching => 'Looking for your computer…',
                  ConnStatus.revoked => 'Removed on your computer',
                  ConnStatus.unpaired => 'Not paired',
                }),
                trailing: app.status == ConnStatus.connected
                    ? null
                    : TextButton(
                        key: const Key('reconnect'),
                        onPressed: app.reconnect,
                        child: const Text('Reconnect'),
                      ),
              ),
              ListTile(
                key: const Key('storage-used'),
                title: const Text('Saved on this phone'),
                subtitle: Text(
                  deps.downloads.downloads.isEmpty &&
                          deps.downloads.books.isEmpty
                      ? 'Nothing yet'
                      : () {
                          final n = {
                            for (final d in deps.downloads.downloads) d.docId,
                            ...deps.downloads.books.keys,
                          }.length;
                          return '$n ${n == 1 ? 'book' : 'books'} · '
                              '${formatBytes(deps.downloads.totalBytes)}';
                        }(),
                ),
              ),
              ListTile(
                key: const Key('background-allowance'),
                title: const Text('Keep downloading with the screen off'),
                subtitle: Text(
                  deps.downloads.backgroundAllowed
                      ? 'Allowed'
                      : 'Android may pause downloads when the screen is off. '
                            'Tap to allow.',
                ),
                onTap: deps.downloads.backgroundAllowed
                    ? null
                    : deps.downloads.requestBackgroundAllowance,
              ),
              const Divider(),
              ListTile(
                leading: const Icon(Icons.qr_code_scanner),
                title: const Text('Re-pair'),
                subtitle: const Text(
                  'Scan a new code, e.g. if Kotoba was reset on your computer',
                ),
                onTap: () => Navigator.of(context).push(
                  MaterialPageRoute<void>(builder: (_) => const PairScreen()),
                ),
              ),
              ListTile(
                leading: Icon(
                  Icons.link_off,
                  color: Theme.of(context).colorScheme.error,
                ),
                title: const Text('Forget this computer'),
                onTap: () => _forget(context, app),
              ),
              const Divider(),
              ExpansionTile(
                key: const Key('advanced'),
                title: const Text('Advanced'),
                shape: const Border(),
                collapsedShape: const Border(),
                children: [
                  ListTile(
                    title: const Text('Computer certificate fingerprint'),
                    subtitle: SelectableText(
                      fp.isEmpty
                          ? 'Not paired'
                          : fp
                                .replaceAllMapped(
                                  RegExp(r'.{2}'),
                                  (m) => '${m[0]}:',
                                )
                                .replaceFirst(RegExp(r':$'), ''),
                      key: const Key('fingerprint'),
                    ),
                  ),
                ],
              ),
              ListTile(
                key: const Key('app-version'),
                title: const Text('Kotoba for Android'),
                subtitle: const Text('Version $appVersion'),
              ),
            ],
          );
        },
      ),
    );
  }

  Future<void> _forget(BuildContext context, AppState app) async {
    final ok = await showDialog<bool>(
      context: context,
      builder: (c) => AlertDialog(
        title: const Text('Forget this computer?'),
        content: const Text(
          'You will need to scan a new QR code to connect again. '
          'Downloaded books stay on this phone.',
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.pop(c, false),
            child: const Text('Cancel'),
          ),
          FilledButton(
            onPressed: () => Navigator.pop(c, true),
            child: const Text('Forget'),
          ),
        ],
      ),
    );
    if (ok == true) await app.forget();
  }
}
