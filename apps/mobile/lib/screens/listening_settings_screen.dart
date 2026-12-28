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
              SkipIntervalTile(app: app, forward: false),
              SkipIntervalTile(app: app, forward: true),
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

/// "Shake to extend": while a sleep timer runs, shaking the phone resets it.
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
        subtitle: const Text('Shake to restart a running sleep timer'),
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

/// "Skip back" / "Skip forward": the desktop's `skip_back_s` /
/// `skip_forward_s` (10, 15, 30, 45 or 60 s; [AppState.skipBackS] /
/// [AppState.skipForwardS]); changeable offline.
class SkipIntervalTile extends StatelessWidget {
  const SkipIntervalTile({
    super.key,
    required this.app,
    required this.forward,
    this.save,
  });
  final AppState app;
  final bool forward;

  /// Test seam; defaults to [AppState.setSkipBackS] / [AppState.setSkipForwardS].
  final Future<void> Function(int)? save;

  static const options = [10, 15, 30, 45, 60];

  @override
  Widget build(BuildContext context) {
    return ListenableBuilder(
      listenable: app,
      builder: (context, _) {
        final value = forward ? app.skipForwardS : app.skipBackS;
        final key = forward ? 'skip_forward_s' : 'skip_back_s';
        return ChoiceTile<int>(
          key: Key(forward ? 'skip-forward-pick' : 'skip-back-pick'),
          title: forward ? 'Skip forward' : 'Skip back',
          subtitle: _sharedSubtitle(app, key),
          value: value,
          options: {for (final s in options) s: '$s seconds'},
          onChanged: (v) => saveSetting(
            context,
            () =>
                (save ?? (forward ? app.setSkipForwardS : app.setSkipBackS))(v),
          ),
        );
      },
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
