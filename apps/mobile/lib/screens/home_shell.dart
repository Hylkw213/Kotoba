import 'package:flutter/material.dart';

import '../app.dart';
import '../state/computer_library.dart';
import '../state/download_manager.dart';

import '../connect/connect_ui.dart';
import '../player/mini_player.dart';
import '../widgets/connection_banner.dart';
import 'downloads_screen.dart';
import 'library_screen.dart';
import 'settings_screen.dart';

/// Bottom tab indices, in display order. The app opens on the Library: the
/// books on this phone. The computer's books open from its name in the
/// Library's bar; what comes from it is followed in Downloads (#344).
const int kLibraryTab = 0, kDownloadsTab = 1, kSettingsTab = 2;

/// Selected bottom tab (one of the k*Tab constants); screens pushed above the
/// shell switch it (e.g. the player's "View" action jumps to the Library).
final ValueNotifier<int> homeTab = ValueNotifier<int>(kLibraryTab);

class HomeShell extends StatefulWidget {
  const HomeShell({super.key});

  @override
  State<HomeShell> createState() => _HomeShellState();
}

class _HomeShellState extends State<HomeShell> {
  /// The computer's books, for the Library and the computer's page.
  ComputerLibrary? _computer;

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    final deps = Deps.of(context);
    _computer ??= ComputerLibrary(app: deps.app, downloads: deps.downloads);
  }

  @override
  void initState() {
    super.initState();
    homeTab.value = kLibraryTab;
    homeTab.addListener(_onTab);
  }

  @override
  void dispose() {
    _computer?.dispose();
    homeTab.removeListener(_onTab);
    super.dispose();
  }

  void _onTab() {
    // Seen on opening Settings, and on leaving it (found while it was open).
    if (_tab == kSettingsTab || _lastTab == kSettingsTab) {
      Deps.of(context).updates?.markSeen();
    }
    _lastTab = _tab;
    setState(() {});
  }

  int _lastTab = kLibraryTab;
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

  /// The Settings tab's icon: a dot when the weekly check found a new version
  /// that hasn't been seen there yet.
  Widget _settingsIcon(Deps deps, {required bool selected}) {
    final icon = Icon(
      selected ? Icons.settings_rounded : Icons.settings_outlined,
    );
    final updates = deps.updates;
    if (updates == null) return icon;
    return ListenableBuilder(
      listenable: updates,
      builder: (context, _) => Badge(
        key: const Key('settings-badge'),
        isLabelVisible: updates.unseen && !selected,
        smallSize: 9,
        backgroundColor: Theme.of(context).colorScheme.primary,
        child: icon,
      ),
    );
  }

  @override
  Widget build(BuildContext context) {
    final deps = Deps.of(context);
    final pages = [
      LibraryScreen(computer: _computer!),
      const DownloadsScreen(),
      const SettingsScreen(),
    ];
    final content = ComputerScope(
      computer: _computer!,
      child: Column(
        children: [
          const ConnectionBanner(),
          Expanded(
            child: IndexedStack(index: _tab, children: pages),
          ),
        ],
      ),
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
              const NavigationDestination(
                icon: Icon(Icons.library_books_outlined),
                selectedIcon: Icon(Icons.library_books_rounded),
                label: 'Library',
              ),
              NavigationDestination(
                icon: _downloadsIcon(deps, selected: _tab == kDownloadsTab),
                label: 'Downloads',
              ),
              NavigationDestination(
                icon: _settingsIcon(deps, selected: _tab == kSettingsTab),
                label: 'Settings',
              ),
            ],
          ),
        ],
      ),
    );
  }
}
