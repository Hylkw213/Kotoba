import 'dart:async';
import 'dart:math' as math;

import 'package:flutter/material.dart';

import '../app.dart';
import '../player/logic/listening_session.dart';
import '../player/reading_sheet.dart' show themeNames;
import '../state/listening_repository.dart';
import '../state/reading_settings.dart';
import '../app_info.dart';
import '../widgets/connection_banner.dart';
import '../logic/app_version.dart';
import '../logic/download_text.dart';
import '../platform.dart';
import '../state/update_checker.dart';
import '../state/app_state.dart';
import '../state/download_manager.dart';
import 'pair_screen.dart';
import 'phone_voice_screen.dart';
import 'start_screen.dart';
import 'words_screen.dart';
import '../ui/ui.dart';

class _Section extends StatelessWidget {
  const _Section(this.text);
  final String text;
  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context);
    return Padding(
      padding: const EdgeInsets.fromLTRB(16, 24, 16, 8),
      child: Semantics(
        header: true,
        child: Text(
          text,
          style: t.textTheme.labelLarge?.copyWith(
            color: t.colorScheme.onSurfaceVariant,
          ),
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
        listenable: Listenable.merge([
          app,
          deps.downloads,
          deps.downloads.local,
        ]),
        builder: (context, _) {
          final d = app.desktop;
          final fp = d?.fp ?? '';
          // A column of at most 600 (centred) on wide screens.
          final side = math.max(
            0.0,
            (MediaQuery.sizeOf(context).width - 600) / 2,
          );
          return ListView(
            padding: EdgeInsets.symmetric(horizontal: side),
            children: [
              const _Section('Connection'),
              _Group(
                children: [
                  if (!app.isPaired)
                    ListTile(
                      key: const Key('pair-computer'),
                      leading: const Icon(Icons.computer_rounded),
                      title: const Text(pairLabel),
                      subtitle: const Text(
                        "For Kotoba's voices, and PDF, Word and other files",
                      ),
                      onTap: () => openPairScreen(context),
                    )
                  else ...[
                    ListTile(
                      title: const Text('Paired computer'),
                      subtitle: Text(d?.name ?? 'None'),
                    ),
                    if (versionNote(
                          phone: appVersion,
                          desktop: app.desktopVersion,
                        )
                        case final note?)
                      ListTile(
                        key: const Key('version-note'),
                        title: Text(note.title),
                        subtitle: Text(note.text),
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
                ],
              ),
              const _Section('Listening'),
              _Group(
                children: [
                  StartAtBodyTile(app: app),
                  AutoRewindTile(app: app),
                  SkipIntervalTile(app: app, forward: false),
                  SkipIntervalTile(app: app, forward: true),
                  ShakeToExtendTile(app: app),
                  if (deps.player?.phoneVoices != null)
                    PhoneVoiceSettingTile(voices: deps.player!.phoneVoices!),
                  if (deps.player?.listening != null)
                    ListeningStatsTile(repository: deps.player!.listening!),
                  if (app.languagesLearning.isNotEmpty)
                    ListTile(
                      key: const Key('saved-words'),
                      title: const Text('Saved words'),
                      subtitle: const Text(
                        'From the books you are learning a language with',
                      ),
                      onTap: () => Navigator.of(context).push(
                        MaterialPageRoute<void>(
                          builder: (_) => const WordsScreen(),
                        ),
                      ),
                    ),
                ],
              ),
              if (deps.reading case final reading?) ...[
                const _Section('Appearance'),
                _Group(children: [ThemeTile(prefs: reading)]),
              ],
              const _Section('Storage'),
              _Group(
                children: [
                  ListTile(
                    key: const Key('storage-used'),
                    title: const Text('Saved on this phone'),
                    subtitle: Text(
                      deps.downloads.downloads.isEmpty &&
                              deps.downloads.books.isEmpty &&
                              deps.downloads.local.docs.isEmpty
                          ? 'Nothing yet'
                          : storageSummary(deps.downloads),
                    ),
                  ),
                  if (app.isPaired)
                    ListTile(
                      key: const Key('background-allowance'),
                      title: const Text('Keep downloading with the screen off'),
                      subtitle: Text(
                        deps.downloads.backgroundAllowed
                            ? 'Allowed'
                            : "Tap so Android doesn't pause them",
                      ),
                      onTap: deps.downloads.backgroundAllowed
                          ? null
                          : deps.downloads.requestBackgroundAllowance,
                    ),
                ],
              ),
              if (app.isPaired) ...[
                const _Section('Pairing'),
                _Group(
                  children: [
                    if (app.onServer)
                      ListTile(
                        key: const Key('let-phone-pair'),
                        enabled: app.isConnected,
                        leading: const Icon(Icons.add_to_home_screen_rounded),
                        title: const Text('Let another phone pair'),
                        subtitle: Text(
                          app.isConnected
                              ? 'Opens ${d?.name ?? 'your server'} to one more '
                                    'phone for 5 minutes'
                              : 'When ${d?.name ?? 'your server'} is in reach',
                        ),
                        onTap: () => _letAnotherPair(context, app),
                      ),
                    ListTile(
                      leading: const Icon(Icons.qr_code_scanner_rounded),
                      title: const Text('Re-pair'),
                      subtitle: const Text(
                        'With this or another computer or server',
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
              ],
              if (deps.updates != null) ...[
                const _Section('Updates'),
                _Group(children: [UpdatesTiles(updates: deps.updates!)]),
              ],
              const _Section('About'),
              _Group(
                children: [
                  if (app.isPaired)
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
                  // From "Check for updates", where it took four lines.
                  const ListTile(
                    key: Key('privacy-note'),
                    title: Text('Privacy'),
                    subtitle: Text(
                      'Update checks ask GitHub for the newest version only; '
                      'like any website, it sees your IP address',
                    ),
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

  Future<void> _letAnotherPair(BuildContext context, AppState app) async {
    final name = app.desktop?.name ?? 'your server';
    String said;
    try {
      await app.api!.letAnotherPhonePair();
      said =
          'On the other phone, open Kotoba, choose "$pairLabel", and tap '
          '$name.';
    } catch (_) {
      said = "Couldn't reach $name. Try again.";
    }
    if (context.mounted) showMessage(context, said);
  }

  Future<void> _forget(BuildContext context, AppState app) async {
    final ok = await showConfirmDialog(
      context,
      title: 'Forget this computer?',
      message:
          'You will need to pair again to connect. '
          'Downloaded books stay on this phone.',
      confirmLabel: 'Forget',
    );
    if (ok == true) await app.forget();
  }
}

/// "Check for updates" and "Check once a week", worded as on the desktop
/// (UpdatesSetting.tsx). Only these two use the internet.
class UpdatesTiles extends StatefulWidget {
  const UpdatesTiles({super.key, required this.updates, this.open});
  final UpdateChecker updates;

  /// Test seam; defaults to [openInBrowser].
  final Future<bool> Function(String url)? open;

  @override
  State<UpdatesTiles> createState() => _UpdatesTilesState();
}

class _UpdatesTilesState extends State<UpdatesTiles> {
  String? _error;

  Future<void> _check() async {
    setState(() => _error = null);
    try {
      await widget.updates.check();
    } on UpdateCheckFailed catch (e) {
      if (mounted) setState(() => _error = e.message);
    }
  }

  Future<void> _open(String url) async {
    if (await (widget.open ?? openInBrowser)(url) || !mounted) return;
    ScaffoldMessenger.maybeOf(
      context,
    )?.showSnackBar(messageSnackBar("Couldn't open the browser. Go to $url"));
  }

  String _status(BuildContext context) {
    final u = widget.updates;
    final have = 'You have Kotoba ${u.currentVersion}.';
    final at = u.checkedAt;
    if (at == null || u.available != null) return have;
    final day = MaterialLocalizations.of(context).formatShortDate(at);
    return '$have No newer version on $day.';
  }

  @override
  Widget build(BuildContext context) {
    final u = widget.updates;
    return ListenableBuilder(
      listenable: u,
      builder: (context, _) {
        final available = u.available;
        return Column(
          children: [
            if (available != null)
              ListTile(
                key: const Key('update-available'),
                title: Text('Kotoba $available is available'),
                subtitle: const Text('From GitHub; update your computer too'),
                trailing: const Icon(Icons.open_in_new_rounded),
                onTap: () => _open(UpdateChecker.releaseUrl(available)),
              ),
            ListTile(
              title: const Text('Check for updates'),
              subtitle: Text(
                _error ?? _status(context),
                key: const Key('update-status'),
              ),
              trailing: TextButton(
                key: const Key('update-check'),
                onPressed: u.checking ? null : _check,
                child: Text(u.checking ? 'Checking…' : 'Check now'),
              ),
            ),
            SwitchListTile(
              key: const Key('update-weekly'),
              title: const Text('Check once a week'),
              subtitle: const Text(
                "A dot on Settings when there's a new version",
              ),
              value: u.weekly,
              onChanged: (v) => _saveSetting(context, () => u.setWeekly(v)),
            ),
          ],
        );
      },
    );
  }
}

/// The end of a desktop setting's subtitle: whether a change made here is
/// on the desktop yet. Changes work offline ([AppState.setAutoRewind] etc.).
String? desktopSettingNote(AppState app, String key) {
  if (!app.isPaired) return null;
  if (app.pendingSettings.contains(key)) {
    return 'sent to your computer when in reach';
  }
  return app.isConnected ? 'synced' : null;
}

String _withNote(String text, String? note) =>
    note == null ? text : '$text · $note';

/// Runs a settings change, with a snackbar if it could not even be saved
/// on the phone.
Future<void> _saveSetting(
  BuildContext context,
  Future<void> Function() f,
) async {
  try {
    await f();
  } catch (_) {
    if (context.mounted) {
      ScaffoldMessenger.maybeOf(
        context,
      )?.showSnackBar(messageSnackBar("Couldn't save this setting"));
    }
  }
}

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
          _withNote(
            'Skip the cover, copyright and contents',
            desktopSettingNote(app, 'start_at_body'),
          ),
        ),
        value: app.startAtBody,
        onChanged: (v) =>
            _saveSetting(context, () => (save ?? app.setStartAtBody)(v)),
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
          _withNote(
            'After a pause, start the sentence again',
            desktopSettingNote(app, 'auto_rewind'),
          ),
        ),
        value: app.autoRewind,
        onChanged: (v) =>
            _saveSetting(context, () => (save ?? app.setAutoRewind)(v)),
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
        final note = app.pendingSettings.contains(key)
            ? desktopSettingNote(app, key)
            : null;
        return ListTile(
          title: Text(forward ? 'Skip forward' : 'Skip back'),
          subtitle: note == null ? null : Text(note),
          trailing: DropdownButton<int>(
            key: Key(forward ? 'skip-forward-pick' : 'skip-back-pick'),
            value: options.contains(value) ? value : null,
            onChanged: (v) {
              if (v == null) return;
              _saveSetting(
                context,
                () =>
                    (save ??
                    (forward ? app.setSkipForwardS : app.setSkipBackS))(v),
              );
            },
            items: [
              for (final s in options)
                DropdownMenuItem(value: s, child: Text('$s seconds')),
            ],
          ),
        );
      },
    );
  }
}

/// "Theme": system, light or dark, for the whole app. Phone-only.
class ThemeTile extends StatelessWidget {
  const ThemeTile({super.key, required this.prefs});
  final ReadingPrefs prefs;

  @override
  Widget build(BuildContext context) => ListenableBuilder(
    listenable: prefs,
    builder: (context, _) => ListTile(
      title: const Text('Theme'),
      trailing: DropdownButton<ThemeMode>(
        key: const Key('theme-pick'),
        value: prefs.theme,
        onChanged: (v) => prefs.theme = v ?? prefs.theme,
        items: [
          for (final e in themeNames.entries)
            DropdownMenuItem(value: e.key, child: Text(e.value)),
        ],
      ),
    ),
  );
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
          title: const Text('Listened on this phone'),
          subtitle: Text(
            s.isEmpty
                ? 'Nothing yet this week'
                : 'Today ${formatListening(s.todayS)} · '
                      'Last 7 days ${formatListening(s.weekS)}',
          ),
          trailing: s.isEmpty && !repository.hasPending
              ? null
              : TextButton(
                  key: const Key('listening-clear'),
                  onPressed: () => _clear(context),
                  child: const Text('Clear'),
                ),
        );
      },
    );
  }
}

/// "2 books, 1 downloading, 1 partly saved · 808.3 MB": what is on the phone;
/// a book counts as downloaded once all of it is here. One that is paused, or
/// was sent with what the computer had, isn't downloading.
String storageSummary(DownloadManager dm) {
  final done = <String>{
    for (final d in dm.downloads) d.docId,
    for (final b in dm.books.values)
      if (b.isComplete) b.docId,
    for (final d in dm.local.docs) d.id,
  };
  final going = {
    for (final id in dm.books.keys)
      if (!done.contains(id) && !dm.isPaused(id)) id,
  };
  final partly = {
    for (final id in dm.books.keys)
      if (!done.contains(id) && dm.isPaused(id)) id,
  };
  String books(int n) => '$n ${n == 1 ? 'book' : 'books'}';
  final what = [
    if (done.isNotEmpty || going.isEmpty && partly.isEmpty) books(done.length),
    if (going.isNotEmpty) '${going.length} downloading',
    if (partly.isNotEmpty) '${partly.length} partly saved',
  ].join(', ');
  return '$what · ${formatBytes(dm.totalBytes + dm.local.totalBytes)}';
}
