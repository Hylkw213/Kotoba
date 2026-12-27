import 'package:flutter/material.dart';
import 'package:flutter/services.dart' show SystemUiOverlayStyle;

import 'screens/home_shell.dart';
import 'screens/start_screen.dart';
import 'state/app_state.dart';
import 'state/download_manager.dart';
import 'state/export_tracker.dart';
import 'state/inbox_manager.dart';
import 'connect/connect_service.dart';
import 'player/player_host.dart';
import 'player/small_window.dart';
import 'state/phone_translation.dart';
import 'state/reading_settings.dart';
import 'theme/kotoba_theme.dart';
import 'state/update_checker.dart';
import 'state/upload_manager.dart';
import 'ui/ui.dart';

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
    this.translation,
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

  /// Translating on the phone itself (null in tests that do not need it).
  final PhoneTranslation? translation;

  static Deps? maybeOf(BuildContext context) =>
      context.dependOnInheritedWidgetOfExactType<Deps>();

  static Deps of(BuildContext context) =>
      context.dependOnInheritedWidgetOfExactType<Deps>()!;

  @override
  bool updateShouldNotify(Deps old) => false;
}

/// For messages that don't belong to a screen (a file opened with Kotoba).
final appMessenger = GlobalKey<ScaffoldMessengerState>();

/// Shows [text] on whatever screen is open, after the first frame.
void showAppMessage(String text) =>
    (WidgetsBinding.instance..ensureVisualUpdate()).addPostFrameCallback((_) {
      appMessenger.currentState?.showSnackBar(
        messageSnackBar(text, duration: const Duration(seconds: 6)),
      );
    }, debugLabel: 'showAppMessage');

class KotobaApp extends StatelessWidget {
  const KotobaApp({super.key, required this.deps});
  final Deps deps;

  @override
  Widget build(BuildContext context) {
    final light = kotobaTheme(Brightness.light);
    final dark = kotobaTheme(Brightness.dark);
    final reading = deps.reading;
    return deps.wrap(
      ListenableBuilder(
        listenable: Listenable.merge([reading]),
        builder: (context, _) => MaterialApp(
          title: 'Kotoba',
          scaffoldMessengerKey: appMessenger,
          theme: light,
          darkTheme: dark,
          themeMode: reading?.theme ?? ThemeMode.system,
          builder: (context, child) => AnnotatedRegion<SystemUiOverlayStyle>(
            value: kotobaOverlayStyle(Theme.of(context).brightness),
            child: SmallWindowHost(child: child ?? const SizedBox.shrink()),
          ),
          home: const _Root(),
        ),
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
    connect: connect,
    updates: updates,
    reading: reading,
    translation: translation,
    child: child,
  );
}

class _Root extends StatelessWidget {
  const _Root();
  @override
  Widget build(BuildContext context) {
    final deps = Deps.of(context);
    final app = deps.app, downloads = deps.downloads;
    return ListenableBuilder(
      listenable: Listenable.merge([
        app,
        deps.uploads,
        downloads.phoneBooks,
        downloads.local,
        downloads.library,
      ]),
      builder: (context, _) {
        // Without a computer the app is there for what is on the phone.
        final start =
            !app.isPaired &&
            downloads.local.docs.isEmpty &&
            downloads.library.ids.isEmpty &&
            deps.uploads.waiting.isEmpty &&
            downloads.downloads.isEmpty &&
            downloads.books.isEmpty;
        return start
            ? const StartScreen()
            // Another computer (or none): nothing of the last one's library.
            : HomeShell(key: ValueKey(app.desktop?.id));
      },
    );
  }
}
