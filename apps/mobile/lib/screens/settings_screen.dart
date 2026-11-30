import 'dart:async';
import 'dart:math' as math;

import 'package:flutter/material.dart';

import '../app.dart';
import '../player/logic/listening_session.dart';
import '../state/listening_repository.dart';
import '../protocol/kotoba_api.dart';
import '../app_info.dart';
import '../widgets/connection_banner.dart';
import '../logic/download_text.dart';
import '../state/app_state.dart';
import 'pair_screen.dart';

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
        listenable: Listenable.merge([app, deps.downloads]),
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
                  ListTile(
                    title: const Text('Paired computer'),
                    subtitle: Text(d?.name ?? 'None'),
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
              ),
              const _Section('Listening'),
              _Group(
                children: [
                  StartAtBodyTile(app: app),
                  AutoRewindTile(app: app),
                  SkipIntervalTile(app: app, forward: false),
                  SkipIntervalTile(app: app, forward: true),
                  ShakeToExtendTile(app: app),
                  if (deps.player?.listening != null)
                    ListeningStatsTile(repository: deps.player!.listening!),
                ],
              ),
              const _Section('Storage'),
              _Group(
                children: [
                  ListTile(
                    key: const Key('storage-used'),
                    title: const Text('Saved on this phone'),
                    subtitle: Text(
                      deps.downloads.downloads.isEmpty &&
                              deps.downloads.books.isEmpty
                          ? 'Nothing yet'
                          : () {
                              final n = {
                                for (final d in deps.downloads.downloads)
                                  d.docId,
                                ...deps.downloads.books.keys,
                              }.length;
                              return '$n ${n == 1 ? 'book' : 'books'} · '
                                  '${formatBytes(deps.downloads.totalBytes)}';
                            }(),
                    ),
                  ),
                  ListTile(
                    key: const Key('background-allowance'),
                    title: const Text('Keep downloading with the screen off'),
                    subtitle: Text(
                      deps.downloads.backgroundAllowed
                          ? 'Allowed'
                          : 'Android may pause downloads when the screen is off. '
                                'Tap to allow.',
                    ),
                    onTap: deps.downloads.backgroundAllowed
                        ? null
                        : deps.downloads.requestBackgroundAllowance,
                  ),
                ],
              ),
              const _Section('Pairing'),
              _Group(
                children: [
                  ListTile(
                    leading: const Icon(Icons.qr_code_scanner_rounded),
                    title: const Text('Re-pair'),
                    subtitle: const Text(
                      'Scan a new code, e.g. if Kotoba was reset on your computer',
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
              const _Section('About'),
              _Group(
                children: [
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
                ],
              ),
              const SizedBox(height: 96),
            ],
          );
        },
      ),
    );
  }

  Future<void> _forget(BuildContext context, AppState app) async {
    final ok = await showDialog<bool>(
      context: context,
      builder: (c) => AlertDialog(
        title: const Text('Forget this computer?'),
        content: const Text(
          'You will need to scan a new QR code to connect again. '
          'Downloaded books stay on this phone.',
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.pop(c, false),
            child: const Text('Cancel'),
          ),
          FilledButton(
            onPressed: () => Navigator.pop(c, true),
            child: const Text('Forget'),
          ),
        ],
      ),
    );
    if (ok == true) await app.forget();
  }
}

/// "Start books at the first chapter": the desktop's `start_at_body` setting,
/// read while connected and written back on toggle.
class StartAtBodyTile extends StatefulWidget {
  const StartAtBodyTile({super.key, required this.app, this.load, this.save});
  final AppState app;

  /// Test seams; default to the connected desktop's api.
  final Future<bool> Function()? load;
  final Future<void> Function(bool)? save;

  @override
  State<StartAtBodyTile> createState() => _StartAtBodyTileState();
}

class _StartAtBodyTileState extends State<StartAtBodyTile> {
  bool? _value;
  bool _saving = false;
  KotobaApi? _loadedFor;
  bool _didLoad = false;

  @override
  void initState() {
    super.initState();
    widget.app.addListener(_maybeLoad);
    _maybeLoad();
  }

  @override
  void dispose() {
    widget.app.removeListener(_maybeLoad);
    super.dispose();
  }

  Future<bool> _doLoad(KotobaApi? a) =>
      widget.load != null ? widget.load!() : a!.getStartAtBody();

  Future<void> _maybeLoad() async {
    final a = widget.app.api;
    if (!widget.app.isConnected || (_didLoad && identical(a, _loadedFor))) {
      return;
    }
    _didLoad = true;
    _loadedFor = a;
    try {
      final v = await _doLoad(a);
      if (!mounted) return;
      setState(() => _value = v);
    } catch (_) {
      _didLoad = false; // retry on the next connection change
    }
  }

  Future<void> _toggle(bool v) async {
    final old = _value;
    setState(() {
      _value = v;
      _saving = true;
    });
    try {
      if (widget.save != null) {
        await widget.save!(v);
      } else {
        await widget.app.api!.setStartAtBody(v);
      }
    } catch (_) {
      if (mounted) {
        setState(() => _value = old);
        ScaffoldMessenger.maybeOf(context)?.showSnackBar(
          const SnackBar(
            content: Text("Couldn't change this on your computer"),
          ),
        );
      }
    } finally {
      if (mounted) setState(() => _saving = false);
    }
  }

  @override
  Widget build(BuildContext context) {
    return ListenableBuilder(
      listenable: widget.app,
      builder: (context, _) {
        final on = widget.app.isConnected && _value != null && !_saving;
        return SwitchListTile(
          key: const Key('start-at-body'),
          title: const Text('Start books at the first chapter'),
          subtitle: Text(
            widget.app.isConnected
                ? 'Skip the cover, copyright, contents and similar pages. '
                      'Synced with your computer.'
                : 'Connect to your computer to change this',
          ),
          value: _value ?? true,
          onChanged: on ? _toggle : null,
        );
      },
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
        subtitle: const Text(
          'While a sleep timer runs, shake the phone to start it over.',
        ),
        value: app.shakeToExtend,
        onChanged: (v) => unawaited(app.setShakeToExtend(v)),
      ),
    );
  }
}

/// "Rewind a little when resuming": the desktop's `auto_rewind` setting. The
/// value is cached on the phone ([AppState.autoRewind]) so it applies, and is
/// shown, offline; changing it needs the desktop (it is global).
class AutoRewindTile extends StatefulWidget {
  const AutoRewindTile({super.key, required this.app, this.save});
  final AppState app;

  /// Test seam; defaults to [AppState.setAutoRewind].
  final Future<void> Function(bool)? save;

  @override
  State<AutoRewindTile> createState() => _AutoRewindTileState();
}

class _AutoRewindTileState extends State<AutoRewindTile> {
  bool _saving = false;

  Future<void> _toggle(bool v) async {
    setState(() => _saving = true);
    try {
      await (widget.save ?? widget.app.setAutoRewind)(v);
    } catch (_) {
      if (mounted) {
        ScaffoldMessenger.maybeOf(context)?.showSnackBar(
          const SnackBar(
            content: Text("Couldn't change this on your computer"),
          ),
        );
      }
    } finally {
      if (mounted) setState(() => _saving = false);
    }
  }

  @override
  Widget build(BuildContext context) {
    return ListenableBuilder(
      listenable: widget.app,
      builder: (context, _) {
        final on = widget.app.isConnected && !_saving;
        return SwitchListTile(
          key: const Key('auto-rewind'),
          title: const Text('Rewind a little when resuming'),
          subtitle: Text(
            widget.app.isConnected
                ? 'After a pause, jump back to the start of the sentence a '
                      'few seconds earlier. Synced with your computer.'
                : 'Connect to your computer to change this',
          ),
          value: widget.app.autoRewind,
          onChanged: on ? _toggle : null,
        );
      },
    );
  }
}

/// "Skip back" / "Skip forward": the desktop's `skip_back_s` / `skip_forward_s`
/// (10, 15, 30, 45 or 60 s). Cached on the phone ([AppState.skipBackS] /
/// [AppState.skipForwardS]) so they apply, and are shown, offline; changing
/// them needs the desktop (they are global).
class SkipIntervalTile extends StatefulWidget {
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
  State<SkipIntervalTile> createState() => _SkipIntervalTileState();
}

class _SkipIntervalTileState extends State<SkipIntervalTile> {
  bool _saving = false;

  Future<void> _pick(int? v) async {
    if (v == null) return;
    setState(() => _saving = true);
    try {
      await (widget.save ??
          (widget.forward
              ? widget.app.setSkipForwardS
              : widget.app.setSkipBackS))(v);
    } catch (_) {
      if (mounted) {
        ScaffoldMessenger.maybeOf(context)?.showSnackBar(
          const SnackBar(
            content: Text("Couldn't change this on your computer"),
          ),
        );
      }
    } finally {
      if (mounted) setState(() => _saving = false);
    }
  }

  @override
  Widget build(BuildContext context) {
    return ListenableBuilder(
      listenable: widget.app,
      builder: (context, _) {
        final on = widget.app.isConnected && !_saving;
        final value = widget.forward
            ? widget.app.skipForwardS
            : widget.app.skipBackS;
        return ListTile(
          title: Text(widget.forward ? 'Skip forward' : 'Skip back'),
          subtitle: widget.app.isConnected
              ? null
              : const Text('Connect to your computer to change this'),
          trailing: DropdownButton<int>(
            key: Key(widget.forward ? 'skip-forward-pick' : 'skip-back-pick'),
            value: SkipIntervalTile.options.contains(value) ? value : null,
            onChanged: on ? _pick : null,
            items: [
              for (final s in SkipIntervalTile.options)
                DropdownMenuItem(value: s, child: Text('$s seconds')),
            ],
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
    final ok = await showDialog<bool>(
      context: context,
      builder: (ctx) => AlertDialog(
        title: const Text('Clear listening history?'),
        content: const Text(
          'This forgets the listening time kept on this phone. '
          'Your computer keeps its own history.',
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.pop(ctx, false),
            child: const Text('Cancel'),
          ),
          TextButton(
            key: const Key('listening-clear-confirm'),
            onPressed: () => Navigator.pop(ctx, true),
            child: const Text('Clear'),
          ),
        ],
      ),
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
