import 'package:flutter/material.dart';

import 'screens/home_shell.dart';
import 'screens/pair_screen.dart';
import 'state/app_state.dart';
import 'state/download_manager.dart';
import 'state/export_tracker.dart';
import 'state/inbox_manager.dart';
import 'player/player_host.dart';
import 'state/upload_manager.dart';

/// Dependency holder available to every screen.
class Deps extends InheritedWidget {
  const Deps({
    super.key,
    required this.app,
    required this.downloads,
    required this.uploads,
    required this.tracker,
    this.inbox,
    this.player,
    required super.child,
  });
  final AppState app;
  final DownloadManager downloads;
  final UploadManager uploads;

  /// Exports started from this phone that are still preparing on the desktop.
  final ExportTracker tracker;

  /// Receives files the desktop sends (null in tests that do not need it).
  final InboxManager? inbox;

  /// The audio player host (null in tests that do not need it).
  final PlayerHost? player;

  static Deps? maybeOf(BuildContext context) =>
      context.dependOnInheritedWidgetOfExactType<Deps>();

  static Deps of(BuildContext context) =>
      context.dependOnInheritedWidgetOfExactType<Deps>()!;

  @override
  bool updateShouldNotify(Deps old) => false;
}

ThemeData _theme(Brightness b) {
  final scheme = ColorScheme.fromSeed(
    seedColor: const Color(0xFF4F7A78), // calm teal-sage
    brightness: b,
  );
  return ThemeData(
    useMaterial3: true,
    colorScheme: scheme,
    cardTheme: const CardThemeData(
      margin: EdgeInsets.symmetric(horizontal: 12, vertical: 4),
    ),
  );
}

class KotobaApp extends StatelessWidget {
  const KotobaApp({super.key, required this.deps});
  final Deps deps;

  @override
  Widget build(BuildContext context) {
    return deps.wrap(
      MaterialApp(
        title: 'Kotoba',
        theme: _theme(Brightness.light),
        darkTheme: _theme(Brightness.dark),
        home: const _Root(),
      ),
    );
  }
}

extension on Deps {
  Widget wrap(Widget child) => Deps(
    app: app,
    downloads: downloads,
    uploads: uploads,
    tracker: tracker,
    inbox: inbox,
    player: player,
    child: child,
  );
}

class _Root extends StatelessWidget {
  const _Root();
  @override
  Widget build(BuildContext context) {
    final app = Deps.of(context).app;
    return ListenableBuilder(
      listenable: app,
      builder: (context, _) =>
          app.isPaired ? const HomeShell() : const PairScreen(),
    );
  }
}
