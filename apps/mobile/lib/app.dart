import 'package:flutter/material.dart';
import 'package:flutter/services.dart' show SystemUiOverlayStyle;

import 'app_message.dart';
import 'deps.dart';
import 'screens/home_shell.dart';
import 'screens/start_screen.dart';
import 'player/small_window.dart';
import 'theme/kotoba_theme.dart';

export 'deps.dart';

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
