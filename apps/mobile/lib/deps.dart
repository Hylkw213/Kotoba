import 'package:flutter/widgets.dart';

import 'connect/connect_service.dart';
import 'player/player_host.dart';
import 'state/app_state.dart';
import 'state/download_manager.dart';
import 'state/export_tracker.dart';
import 'state/inbox_manager.dart';
import 'state/reading_settings.dart';
import 'state/update_checker.dart';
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
    this.connect,
    this.updates,
    this.reading,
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

  /// Kotoba Connect: the desktop's session and remote control (null in tests).
  final ConnectService? connect;

  /// "Check for updates" (null in tests that do not need it).
  final UpdateChecker? updates;

  /// Reading settings and the theme (null in tests that do not need them:
  /// the defaults).
  final ReadingPrefs? reading;

  static Deps? maybeOf(BuildContext context) =>
      context.dependOnInheritedWidgetOfExactType<Deps>();

  static Deps of(BuildContext context) =>
      context.dependOnInheritedWidgetOfExactType<Deps>()!;

  @override
  bool updateShouldNotify(Deps old) => false;
}
