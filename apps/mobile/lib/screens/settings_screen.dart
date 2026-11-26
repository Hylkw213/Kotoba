import 'package:flutter/material.dart';

import '../app.dart';
import '../app_info.dart';
import '../widgets/connection_banner.dart';
import 'book_screen.dart' show formatBytes;
import '../state/app_state.dart';
import 'pair_screen.dart';

class _Section extends StatelessWidget {
  const _Section(this.text);
  final String text;
  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context);
    return Padding(
      padding: const EdgeInsets.fromLTRB(16, 24, 16, 8),
      child: Text(
        text,
        style: t.textTheme.labelLarge?.copyWith(
          color: t.colorScheme.onSurfaceVariant,
        ),
      ),
    );
  }
}

/// Rounded M3 group on surfaceContainerLow; ListTiles inside, subtitles in
/// onSurfaceVariant.
class _Group extends StatelessWidget {
  const _Group({required this.children});
  final List<Widget> children;
  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context);
    return Padding(
      padding: const EdgeInsets.symmetric(horizontal: 16),
      child: Material(
        color: t.colorScheme.surfaceContainerLow,
        borderRadius: BorderRadius.circular(16),
        clipBehavior: Clip.antiAlias,
        child: ListTileTheme(
          data: ListTileThemeData(
            subtitleTextStyle: t.textTheme.bodyMedium?.copyWith(
              color: t.colorScheme.onSurfaceVariant,
            ),
          ),
          child: Column(children: children),
        ),
      ),
    );
  }
}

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
              const _Section('Connection'),
              _Group(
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
                ],
              ),
              const _Section('Storage'),
              _Group(
                children: [
                  ListTile(
                    key: const Key('storage-used'),
                    title: const Text('Saved on this phone'),
                    subtitle: Text(
                      deps.downloads.downloads.isEmpty &&
                              deps.downloads.books.isEmpty
                          ? 'Nothing yet'
                          : () {
                              final n = {
                                for (final d in deps.downloads.downloads)
                                  d.docId,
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
                ],
              ),
              const _Section('Pairing'),
              _Group(
                children: [
                  ListTile(
                    leading: const Icon(Icons.qr_code_scanner_rounded),
                    title: const Text('Re-pair'),
                    subtitle: const Text(
                      'Scan a new code, e.g. if Kotoba was reset on your computer',
                    ),
                    onTap: () => Navigator.of(context).push(
                      MaterialPageRoute<void>(
                        builder: (_) => const PairScreen(),
                      ),
                    ),
                  ),
                  ListTile(
                    leading: Icon(
                      Icons.link_off_rounded,
                      color: Theme.of(context).colorScheme.error,
                    ),
                    title: Text(
                      'Forget this computer',
                      style: TextStyle(
                        color: Theme.of(context).colorScheme.error,
                      ),
                    ),
                    onTap: () => _forget(context, app),
                  ),
                ],
              ),
              const _Section('About'),
              _Group(
                children: [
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
              ),
              const SizedBox(height: 96),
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
