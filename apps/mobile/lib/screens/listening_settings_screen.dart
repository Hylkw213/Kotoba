import 'dart:async';

import 'package:flutter/material.dart';

import '../deps.dart';
import '../player/logic/listening_session.dart';
import '../state/app_state.dart';
import '../state/listening_repository.dart';
import '../theme/tokens.dart';
import '../ui/ui.dart';
import '../widgets/settings_page.dart';
import '../player/phone_voice_screen.dart';

/// Settings > Listening: how books play, and how much was listened to.
class ListeningSettingsScreen extends StatelessWidget {
  const ListeningSettingsScreen({super.key});

  @override
  Widget build(BuildContext context) {
    final deps = Deps.of(context);
    final app = deps.app;
    return Scaffold(
      appBar: AppBar(title: const Text('Listening')),
      body: SettingsColumn(
        children: [
          GroupCard(
            children: [
              AutoRewindTile(app: app),
              StartAtBodyTile(app: app),
              ShakeToExtendTile(app: app),
              if (deps.player?.phoneVoices case final voices?)
                PhoneVoiceSettingTile(voices: voices),
            ],
          ),
          if (deps.player?.listening case final listening?) ...[
            const SizedBox(height: Space.s7),
            GroupCard(children: [ListeningStatsTile(repository: listening)]),
          ],
        ],
      ),
    );
  }
}

/// The subtitle of a setting shared with the desktop: [text], or, while a
/// change made here isn't on the desktop yet, that it will be. Changes work
/// offline ([AppState.setAutoRewind] etc.).
String? _sharedSubtitle(AppState app, String key, [String? text]) =>
    app.isPaired && app.pendingSettings.contains(key)
    ? 'Sent to your computer when in reach'
    : text;

/// "Start books at the first chapter": the desktop's `start_at_body` setting
/// ([AppState.startAtBody]); changeable offline.
class StartAtBodyTile extends StatelessWidget {
  const StartAtBodyTile({super.key, required this.app, this.save});
  final AppState app;

  /// Test seam; defaults to [AppState.setStartAtBody].
  final Future<void> Function(bool)? save;

  @override
  Widget build(BuildContext context) {
    return ListenableBuilder(
      listenable: app,
      builder: (context, _) => SwitchListTile(
        key: const Key('start-at-body'),
        title: const Text('Start books at the first chapter'),
        subtitle: Text(
          _sharedSubtitle(
            app,
            'start_at_body',
            'Skip the cover, copyright and contents',
          )!,
        ),
        value: app.startAtBody,
        onChanged: (v) =>
            saveSetting(context, () => (save ?? app.setStartAtBody)(v)),
      ),
    );
  }
}

/// "Shake to extend": in a sleep timer's last minutes, shaking the phone resets it.
/// Phone-only (local prefs, never synced to the desktop), so it works offline.
class ShakeToExtendTile extends StatelessWidget {
  const ShakeToExtendTile({super.key, required this.app});
  final AppState app;

  @override
  Widget build(BuildContext context) {
    return ListenableBuilder(
      listenable: app,
      builder: (context, _) => SwitchListTile(
        key: const Key('shake-to-extend'),
        title: const Text('Shake to extend'),
        subtitle: const Text(
          'Shake in the last 2 minutes to restart the sleep timer',
        ),
        value: app.shakeToExtend,
        onChanged: (v) => unawaited(app.setShakeToExtend(v)),
      ),
    );
  }
}

/// "Rewind a little when resuming": the desktop's `auto_rewind` setting
/// ([AppState.autoRewind]); changeable offline.
class AutoRewindTile extends StatelessWidget {
  const AutoRewindTile({super.key, required this.app, this.save});
  final AppState app;

  /// Test seam; defaults to [AppState.setAutoRewind].
  final Future<void> Function(bool)? save;

  @override
  Widget build(BuildContext context) {
    return ListenableBuilder(
      listenable: app,
      builder: (context, _) => SwitchListTile(
        key: const Key('auto-rewind'),
        title: const Text('Rewind a little when resuming'),
        subtitle: Text(
          _sharedSubtitle(
            app,
            'auto_rewind',
            'After a pause, start the sentence again',
          )!,
        ),
        value: app.autoRewind,
        onChanged: (v) =>
            saveSetting(context, () => (save ?? app.setAutoRewind)(v)),
      ),
    );
  }
}

/// Today / this week of listening on this phone, with a button that clears
/// it (item 9 of the listening-features plan). Sessions sync to the desktop's
/// Stats page; clearing here only forgets this phone's copy.
class ListeningStatsTile extends StatelessWidget {
  const ListeningStatsTile({super.key, required this.repository});
  final ListeningRepository repository;

  Future<void> _clear(BuildContext context) async {
    final paired = Deps.maybeOf(context)?.app.isPaired ?? true;
    final ok = await showConfirmDialog(
      context,
      title: 'Clear listening history?',
      message:
          'This forgets the listening time kept on this phone.'
          '${paired ? ' Your computer keeps its own history.' : ''}',
      confirmLabel: 'Clear',
      confirmKey: const Key('listening-clear-confirm'),
    );
    if (ok == true) await repository.clear();
  }

  @override
  Widget build(BuildContext context) {
    return ListenableBuilder(
      listenable: repository,
      builder: (context, _) {
        final s = repository.summary;
        return ListTile(
          key: const Key('listening-stats'),
          // The button's own room is part of the gap at the end.
          contentPadding: const EdgeInsetsDirectional.only(
            start: Space.s7,
            end: Space.s6,
          ),
          title: const Text('Listened on this phone'),
          subtitle: Text(
            s.isEmpty
                ? 'Nothing yet this week'
                : 'Today ${formatListening(s.todayS)} · '
                      'Last 7 days ${formatListening(s.weekS)}',
          ),
          trailing: s.isEmpty && !repository.hasPending
              ? null
              : TouchIconButton(
                  key: const Key('listening-clear'),
                  icon: const Icon(Icons.delete_outline_rounded),
                  tooltip: 'Clear listening history',
                  onPressed: () => unawaited(_clear(context)),
                ),
        );
      },
    );
  }
}
