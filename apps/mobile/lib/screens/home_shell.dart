import 'package:flutter/material.dart';

import '../app.dart';
import '../state/download_manager.dart';

import '../connect/connect_ui.dart';
import '../player/mini_player.dart';
import '../widgets/connection_banner.dart';
import 'downloads_screen.dart';
import 'library_screen.dart';
import 'settings_screen.dart';

/// Bottom tab indices, in display order. Downloads is the default tab.
const int kDownloadsTab = 0, kLibraryTab = 1, kSettingsTab = 2;

/// Selected bottom tab (one of the k*Tab constants); screens pushed above the
/// shell switch it (e.g. the book screen's "View" action jumps to Downloads).
final ValueNotifier<int> homeTab = ValueNotifier<int>(kDownloadsTab);

class HomeShell extends StatefulWidget {
  const HomeShell({super.key});

  @override
  State<HomeShell> createState() => _HomeShellState();
}

class _HomeShellState extends State<HomeShell> {
  @override
  void initState() {
    super.initState();
    homeTab.value = kDownloadsTab;
    homeTab.addListener(_onTab);
  }

  @override
  void dispose() {
    homeTab.removeListener(_onTab);
    super.dispose();
  }

  void _onTab() => setState(() {});
  int get _tab => homeTab.value;

  /// The Downloads tab's icon: a dot while something is being prepared or
  /// downloaded ("busy", so neutral, not error red: the covers are the only
  /// colour).
  Widget _downloadsIcon(Deps deps, {required bool selected}) =>
      ListenableBuilder(
        listenable: Listenable.merge([deps.tracker, deps.downloads]),
        builder: (context, _) {
          final busy =
              deps.tracker.hasRunning ||
              deps.downloads.active.values.any(
                (a) => a.status == ActiveStatus.running,
              );
          return Badge(
            key: const Key('downloads-badge'),
            isLabelVisible: busy,
            smallSize: 9,
            backgroundColor: Theme.of(context).colorScheme.primary,
            child: Icon(
              selected
                  ? Icons.download_done_rounded
                  : Icons.download_done_outlined,
            ),
          );
        },
      );

  @override
  Widget build(BuildContext context) {
    final deps = Deps.of(context);
    const pages = [DownloadsScreen(), LibraryScreen(), SettingsScreen()];
    final content = Column(
      children: [
        const ConnectionBanner(),
        Expanded(
          child: IndexedStack(index: _tab, children: pages),
        ),
      ],
    );
    return Scaffold(
      body: SafeArea(bottom: false, child: content),
      bottomNavigationBar: Column(
        mainAxisSize: MainAxisSize.min,
        children: [
          const DesktopBar(),
          const MiniPlayer(),
          NavigationBar(
            selectedIndex: _tab,
            onDestinationSelected: (i) => homeTab.value = i,
            destinations: [
              NavigationDestination(
                icon: _downloadsIcon(deps, selected: _tab == kDownloadsTab),
                label: 'Downloads',
              ),
              const NavigationDestination(
                icon: Icon(Icons.library_books_outlined),
                selectedIcon: Icon(Icons.library_books_rounded),
                label: 'Library',
              ),
              const NavigationDestination(
                icon: Icon(Icons.settings_outlined),
                selectedIcon: Icon(Icons.settings_rounded),
                label: 'Settings',
              ),
            ],
          ),
        ],
      ),
    );
  }
}
