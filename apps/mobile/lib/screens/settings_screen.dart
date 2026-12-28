import 'package:flutter/material.dart';

import '../deps.dart';
import '../app_info.dart';
import '../logic/app_version.dart';
import '../player/reading_sheet.dart' show themeNames;
import '../state/app_state.dart';
import '../state/reading_settings.dart';
import '../ui/ui.dart';
import '../theme/tokens.dart';
import 'about_screen.dart';
import '../widgets/settings_page.dart';
import 'computer_settings_screen.dart';
import 'listening_settings_screen.dart';
import 'start_screen.dart';
import 'words_screen.dart';

/// The Settings tab: a few rows that fit on one screen. A new setting goes
/// on the page it belongs to, not here.
class SettingsScreen extends StatelessWidget {
  const SettingsScreen({super.key});

  void _open(BuildContext context, Widget page) =>
      Navigator.of(context).push(MaterialPageRoute<void>(builder: (_) => page));

  @override
  Widget build(BuildContext context) {
    final deps = Deps.of(context);
    final app = deps.app;
    const chevron = Icon(Icons.chevron_right_rounded);
    return Scaffold(
      appBar: AppBar(title: const Text('Settings')),
      body: ListenableBuilder(
        listenable: Listenable.merge([app, deps.updates]),
        builder: (context, _) => SettingsColumn(
          children: [
            GroupCard(children: _computer(context, app)),
            const SizedBox(height: Space.s7),
            GroupCard(
              children: [
                ListTile(
                  key: const Key('listening-settings'),
                  leading: const Icon(Icons.headphones_rounded),
                  title: const Text('Listening'),
                  trailing: chevron,
                  onTap: () => _open(context, const ListeningSettingsScreen()),
                ),
                if (app.languagesLearning.isNotEmpty)
                  ListTile(
                    key: const Key('saved-words'),
                    leading: const Icon(Icons.translate_rounded),
                    title: const Text('Saved words'),
                    trailing: chevron,
                    onTap: () => _open(context, const WordsScreen()),
                  ),
                if (deps.reading case final reading?) ThemeTile(prefs: reading),
                ListTile(
                  key: const Key('about'),
                  leading: const Icon(Icons.info_outline_rounded),
                  title: const Text('About'),
                  // What the dot on the Settings tab is for.
                  subtitle: switch (deps.updates?.available) {
                    final v? => Text('Kotoba $v is available'),
                    null => null,
                  },
                  trailing: chevron,
                  onTap: () => _open(context, const AboutScreen()),
                ),
              ],
            ),
          ],
        ),
      ),
    );
  }

  /// The paired computer, or how to pair one.
  List<Widget> _computer(BuildContext context, AppState app) {
    if (!app.isPaired) {
      return [
        ListTile(
          key: const Key('pair-computer'),
          leading: const Icon(Icons.computer_rounded),
          title: const Text('Pair with your computer'),
          subtitle: const Text(
            "For Kotoba's voices, and PDF, Word and other files",
          ),
          trailing: const Icon(Icons.chevron_right_rounded),
          onTap: () => openPairScreen(context),
        ),
      ];
    }
    final note = versionNote(phone: appVersion, desktop: app.desktopVersion);
    return [
      ComputerTile(
        key: const Key('computer'),
        app: app,
        onTap: () => Navigator.of(context).push(
          MaterialPageRoute<void>(
            builder: (_) => const ComputerSettingsScreen(),
          ),
        ),
      ),
      if (note != null)
        ListTile(
          key: const Key('version-note'),
          leading: const Icon(Icons.sync_problem_rounded),
          title: Text(note.title),
          subtitle: Text(note.text),
        ),
    ];
  }
}

/// "Theme": system, light or dark, for the whole app. Phone-only.
class ThemeTile extends StatelessWidget {
  const ThemeTile({super.key, required this.prefs});
  final ReadingPrefs prefs;

  @override
  Widget build(BuildContext context) => ListenableBuilder(
    listenable: prefs,
    builder: (context, _) => ChoiceTile<ThemeMode>(
      key: const Key('theme-pick'),
      leading: const Icon(Icons.contrast_rounded),
      title: 'Theme',
      value: prefs.theme,
      options: themeNames,
      onChanged: (v) => prefs.theme = v,
    ),
  );
}
