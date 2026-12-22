import 'dart:async';

import 'package:flutter/material.dart';

import '../state/local_books.dart';
import '../app.dart';
import '../player/logic/timeline_map.dart' show formatHms;
import '../widgets/cover.dart';
import '../player/logic/speed.dart';
import '../player/skip_icon.dart';
import 'connect_service.dart';

/// The desktop player supports the same 0.5-3.5 range; the remote buttons
/// move 0.1 per tap like the desktop's arrow keys.
const _remoteMinSpeed = speedMin;
const _remoteMaxSpeed = speedMax;

String _speedText(double s) => speedMultiplierText(s);

double _stepSpeed(double s, int dir) => snapSpeed(s + dir * 0.1);

/// Rebuilds [builder] about once a second while mounted (interpolated
/// progress). Only built while the desktop session is shown.
class _Ticking extends StatefulWidget {
  const _Ticking({required this.builder});
  final WidgetBuilder builder;
  @override
  State<_Ticking> createState() => _TickingState();
}

class _TickingState extends State<_Ticking> {
  Timer? _t;
  @override
  void initState() {
    super.initState();
    _t = Timer.periodic(const Duration(seconds: 1), (_) {
      if (mounted) setState(() {});
    });
  }

  @override
  void dispose() {
    _t?.cancel();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) => widget.builder(context);
}

/// "Playing/Paused on (desktop)" bar above the bottom navigation: shown while
/// the desktop is the active device ([ConnectService.desktopActive]).
class DesktopBar extends StatelessWidget {
  const DesktopBar({super.key});

  @override
  Widget build(BuildContext context) {
    final deps = Deps.of(context);
    final connect = deps.connect;
    if (connect == null) return const SizedBox.shrink();
    final host = deps.player;
    return ListenableBuilder(
      listenable: Listenable.merge([connect, ?host, ?host?.current]),
      builder: (context, _) {
        final d = connect.desktop;
        if (d == null || !connect.desktopActive) {
          return const SizedBox.shrink();
        }
        return _Ticking(builder: (context) => _bar(context, connect));
      },
    );
  }

  Widget _bar(BuildContext context, ConnectService connect) {
    final d = connect.desktop!;
    final fwd = Deps.of(context).app.skipForwardS;
    final cs = Theme.of(context).colorScheme;
    final tt = Theme.of(context).textTheme;
    final pos = connect.desktopPositionMs();
    final frac = (d.durationMs ?? 0) > 0
        ? (pos / d.durationMs!).clamp(0.0, 1.0)
        : 0.0;
    final head =
        '${d.playing ? 'Playing' : 'Paused'} on ${connect.desktopLabel}';
    final sub = connect.message ?? head;
    return Material(
      key: const Key('desktop-bar'),
      color: cs.secondaryContainer,
      child: Column(
        mainAxisSize: MainAxisSize.min,
        children: [
          LinearProgressIndicator(
            key: const Key('desktop-progress'),
            value: frac,
            minHeight: 2,
            semanticsLabel: 'Desktop playback progress',
            semanticsValue: '${(frac * 100).round()}%',
            color: cs.primary,
            backgroundColor: cs.onSurface.withValues(alpha: 0.12),
          ),
          InkWell(
            onTap: () => showRemoteSheet(context),
            child: ConstrainedBox(
              constraints: const BoxConstraints(minHeight: 62),
              child: Padding(
                padding: const EdgeInsets.fromLTRB(8, 7, 4, 7),
                child: Row(
                  children: [
                    SizedBox(
                      width: 48,
                      height: 48,
                      child: CoverImage.id(d.docId, width: 48, height: 48),
                    ),
                    const SizedBox(width: 12),
                    Expanded(
                      child: Column(
                        mainAxisAlignment: MainAxisAlignment.center,
                        crossAxisAlignment: CrossAxisAlignment.start,
                        children: [
                          Row(
                            children: [
                              if (connect.message == null) ...[
                                Icon(
                                  Icons.computer_rounded,
                                  size: 16,
                                  color: cs.onSurface,
                                ),
                                const SizedBox(width: 4),
                              ],
                              Expanded(
                                child: Text(
                                  sub,
                                  key: const Key('desktop-subtitle'),
                                  maxLines: 1,
                                  overflow: TextOverflow.ellipsis,
                                  style: tt.labelMedium?.copyWith(
                                    color: cs.onSurface,
                                  ),
                                ),
                              ),
                            ],
                          ),
                          Text(
                            d.title ?? 'Book',
                            key: const Key('desktop-title'),
                            maxLines: 1,
                            overflow: TextOverflow.ellipsis,
                            style: tt.titleSmall,
                          ),
                        ],
                      ),
                    ),
                    IconButton.filled(
                      key: const Key('desktop-play-pause'),
                      tooltip: d.playing ? 'Pause' : 'Play',
                      style: IconButton.styleFrom(
                        minimumSize: const Size(48, 48),
                      ),
                      icon: Icon(
                        d.playing
                            ? Icons.pause_rounded
                            : Icons.play_arrow_rounded,
                      ),
                      onPressed: () => connect.sendToDesktop({
                        'action': d.playing ? 'pause' : 'play',
                      }),
                    ),
                    IconButton(
                      key: const Key('desktop-skip'),
                      tooltip: 'Forward $fwd seconds',
                      icon: SkipIcon(seconds: fwd, forward: true),
                      onPressed: () => connect.sendToDesktop({
                        'action': 'skip',
                        'delta_ms': fwd * 1000,
                      }),
                    ),
                  ],
                ),
              ),
            ),
          ),
        ],
      ),
    );
  }
}

/// The full remote for the desktop's session.
Future<void> showRemoteSheet(BuildContext context) {
  final connect = Deps.of(context).connect;
  if (connect == null) return Future.value();
  return showModalBottomSheet<void>(
    context: context,
    showDragHandle: true,
    isScrollControlled: true,
    builder: (sheet) => _RemoteSheet(connect: connect),
  );
}

class _RemoteSheet extends StatefulWidget {
  const _RemoteSheet({required this.connect});
  final ConnectService connect;
  @override
  State<_RemoteSheet> createState() => _RemoteSheetState();
}

class _RemoteSheetState extends State<_RemoteSheet> {
  double? _drag;

  /// The speed slider while it is dragged: sent when let go, not each step.
  double? _speedDrag;

  void _sendSpeed(double v) =>
      _c.sendToDesktop({'action': 'speed', 'speed': snapSpeed(v)});

  ConnectService get _c => widget.connect;

  @override
  Widget build(BuildContext context) {
    return ListenableBuilder(
      listenable: _c,
      builder: (context, _) {
        final d = _c.desktop;
        if (d == null || !_c.streamUp) {
          // The session ended (or the link dropped): nothing to control.
          WidgetsBinding.instance.addPostFrameCallback((_) {
            if (context.mounted) Navigator.of(context).maybePop();
          });
          return const SizedBox.shrink();
        }
        final app = Deps.of(context).app;
        final back = app.skipBackS;
        final fwd = app.skipForwardS;
        final cs = Theme.of(context).colorScheme;
        final tt = Theme.of(context).textTheme;
        return _Ticking(
          builder: (context) {
            final dur = d.durationMs ?? 0;
            final pos = _c.desktopPositionMs();
            final shown = (_drag ?? pos.toDouble()).clamp(
              0.0,
              dur > 0 ? dur.toDouble() : 1.0,
            );
            final ch = d.chapterTitle;
            return SafeArea(
              child: Padding(
                padding: const EdgeInsets.fromLTRB(20, 0, 20, 16),
                child: Column(
                  mainAxisSize: MainAxisSize.min,
                  children: [
                    // As the phone's own player shows the book.
                    CoverImage.id(
                      d.docId,
                      key: const Key('remote-cover'),
                      width: 96,
                      height: 96,
                      title: d.title,
                    ),
                    const SizedBox(height: 12),
                    Text(
                      d.title ?? 'Book',
                      key: const Key('remote-title'),
                      style: tt.titleMedium,
                      textAlign: TextAlign.center,
                      maxLines: 2,
                      overflow: TextOverflow.ellipsis,
                    ),
                    Text(
                      [
                        '${d.playing ? 'Playing' : 'Paused'} on ${_c.desktopLabel}',
                        if (ch != null && ch.isNotEmpty) ch,
                      ].join(' · '),
                      style: tt.bodySmall?.copyWith(color: cs.onSurfaceVariant),
                      textAlign: TextAlign.center,
                      maxLines: 1,
                      overflow: TextOverflow.ellipsis,
                    ),
                    const SizedBox(height: 8),
                    Slider(
                      key: const Key('remote-seek'),
                      label: formatHms(shown.round()),
                      semanticFormatterCallback: (v) =>
                          '${formatHms(v.round())} of ${formatHms(dur)}',
                      value: dur > 0 ? shown : 0,
                      max: dur > 0 ? dur.toDouble() : 1.0,
                      onChanged: dur > 0
                          ? (v) => setState(() => _drag = v)
                          : null,
                      onChangeEnd: (v) {
                        setState(() => _drag = null);
                        _c.sendToDesktop({
                          'action': 'seek',
                          'position_ms': v.round(),
                        });
                      },
                    ),
                    Row(
                      mainAxisAlignment: MainAxisAlignment.spaceBetween,
                      children: [
                        Text(formatHms(shown.round()), style: tt.bodySmall),
                        Text(
                          dur > 0 ? formatHms(dur) : '',
                          style: tt.bodySmall,
                        ),
                      ],
                    ),
                    Row(
                      mainAxisAlignment: MainAxisAlignment.center,
                      children: [
                        IconButton(
                          key: const Key('remote-prev-chapter'),
                          tooltip: 'Previous chapter',
                          icon: const Icon(Icons.skip_previous_rounded),
                          onPressed: () => _c.sendToDesktop({
                            'action': 'chapter',
                            'delta': -1,
                          }),
                        ),
                        IconButton(
                          key: const Key('remote-back'),
                          tooltip: 'Back $back seconds',
                          icon: SkipIcon(seconds: back, forward: false),
                          onPressed: () => _c.sendToDesktop({
                            'action': 'skip',
                            'delta_ms': -back * 1000,
                          }),
                        ),
                        IconButton.filled(
                          key: const Key('remote-play-pause'),
                          style: IconButton.styleFrom(
                            minimumSize: const Size(56, 56),
                          ),
                          tooltip: d.playing ? 'Pause' : 'Play',
                          icon: Icon(
                            d.playing
                                ? Icons.pause_rounded
                                : Icons.play_arrow_rounded,
                          ),
                          onPressed: () => _c.sendToDesktop({
                            'action': d.playing ? 'pause' : 'play',
                          }),
                        ),
                        IconButton(
                          key: const Key('remote-forward'),
                          tooltip: 'Forward $fwd seconds',
                          icon: SkipIcon(seconds: fwd, forward: true),
                          onPressed: () => _c.sendToDesktop({
                            'action': 'skip',
                            'delta_ms': fwd * 1000,
                          }),
                        ),
                        IconButton(
                          key: const Key('remote-next-chapter'),
                          tooltip: 'Next chapter',
                          icon: const Icon(Icons.skip_next_rounded),
                          onPressed: () => _c.sendToDesktop({
                            'action': 'chapter',
                            'delta': 1,
                          }),
                        ),
                      ],
                    ),
                    const SizedBox(height: 8),
                    // The phone player's speed control: −, slider, +, presets.
                    Text(
                      _speedText(_speedDrag ?? d.speed),
                      key: const Key('remote-speed'),
                      style: tt.titleMedium,
                    ),
                    Row(
                      children: [
                        IconButton.outlined(
                          key: const Key('remote-speed-down'),
                          tooltip: 'Slower',
                          icon: const Icon(Icons.remove_rounded),
                          onPressed: d.speed <= _remoteMinSpeed + 0.001
                              ? null
                              : () => _sendSpeed(_stepSpeed(d.speed, -1)),
                        ),
                        Expanded(
                          child: Slider(
                            key: const Key('remote-speed-slider'),
                            min: speedMin,
                            max: speedMax,
                            divisions: speedDivisions,
                            value: snapSpeed(_speedDrag ?? d.speed),
                            label: _speedText(_speedDrag ?? d.speed),
                            semanticFormatterCallback: (v) =>
                                _speedText(snapSpeed(v)),
                            onChanged: (v) =>
                                setState(() => _speedDrag = snapSpeed(v)),
                            onChangeEnd: (v) {
                              setState(() => _speedDrag = null);
                              _sendSpeed(v);
                            },
                          ),
                        ),
                        IconButton.outlined(
                          key: const Key('remote-speed-up'),
                          tooltip: 'Faster',
                          icon: const Icon(Icons.add_rounded),
                          onPressed: d.speed >= _remoteMaxSpeed - 0.001
                              ? null
                              : () => _sendSpeed(_stepSpeed(d.speed, 1)),
                        ),
                      ],
                    ),
                    Wrap(
                      spacing: 8,
                      runSpacing: 8,
                      children: [
                        for (final v in speedPresets)
                          ChoiceChip(
                            key: Key('remote-speed-$v'),
                            label: Text(_speedText(v)),
                            selected: (d.speed - v).abs() < 1e-6,
                            onSelected: (_) => _sendSpeed(v),
                          ),
                      ],
                    ),
                    const SizedBox(height: 16),
                    Row(
                      mainAxisAlignment: MainAxisAlignment.spaceBetween,
                      children: [
                        TextButton(
                          key: const Key('remote-stop'),
                          style: TextButton.styleFrom(
                            minimumSize: const Size(48, 48),
                          ),
                          onPressed: () => _c.sendToDesktop({'action': 'stop'}),
                          // Which one stops: this sheet is about the computer.
                          child: Text('Stop on ${_c.desktopLabel}'),
                        ),
                        FilledButton.tonalIcon(
                          key: const Key('remote-play-here'),
                          style: FilledButton.styleFrom(
                            minimumSize: const Size(48, 48),
                          ),
                          icon: const Icon(Icons.phone_android_rounded),
                          label: const Text('Play here'),
                          onPressed: () async {
                            final nav = Navigator.of(context);
                            final ok = await _c.playHere();
                            if (ok && nav.mounted) nav.pop();
                          },
                        ),
                      ],
                    ),
                    if (_c.message != null)
                      Padding(
                        padding: const EdgeInsets.only(top: 8),
                        child: Text(
                          _c.message!,
                          key: const Key('remote-message'),
                          style: tt.bodySmall?.copyWith(color: cs.error),
                        ),
                      ),
                  ],
                ),
              ),
            );
          },
        );
      },
    );
  }
}

/// The "Connect to a device" button (player screen and mini player).
class DevicesButton extends StatelessWidget {
  const DevicesButton({super.key});

  @override
  Widget build(BuildContext context) {
    final deps = Deps.maybeOf(context);
    final connect = deps?.connect;
    if (connect == null) return const SizedBox.shrink();
    final app = deps!.app;
    return ListenableBuilder(
      listenable: Listenable.merge([connect, app]),
      builder: (context, _) {
        // Only with a desktop to switch to: paired and in reach (or its
        // stream is up). Offline the sheet could only list this phone.
        final reachable =
            connect.streamUp ||
            (app.isConnected &&
                (connect.desktopName?.call()?.trim().isNotEmpty ?? false));
        if (!reachable) return const SizedBox.shrink();
        return IconButton(
          key: const Key('devices-button'),
          tooltip: 'Devices',
          style: IconButton.styleFrom(minimumSize: const Size(48, 48)),
          icon: const Icon(Icons.devices_rounded),
          onPressed: () => showDevicesSheet(context),
        );
      },
    );
  }
}

Future<void> showDevicesSheet(BuildContext context) {
  final deps = Deps.of(context);
  final connect = deps.connect;
  if (connect == null) return Future.value();
  final messenger = ScaffoldMessenger.maybeOf(context);
  return showModalBottomSheet<void>(
    context: context,
    showDragHandle: true,
    builder: (sheet) => SafeArea(
      child: ListenableBuilder(
        listenable: Listenable.merge([connect, ?deps.player]),
        builder: (context, _) {
          final d = connect.desktop;
          final phone = deps.player?.current;
          final onlyHere =
              phone != null && LocalBooks.owns(phone.download.docId);
          final desktopActive = connect.desktopActive;
          final cs = Theme.of(context).colorScheme;
          return Column(
            mainAxisSize: MainAxisSize.min,
            children: [
              ListTile(
                key: const Key('device-phone'),
                leading: const Icon(Icons.phone_android_rounded),
                title: const Text('This phone'),
                titleTextStyle: _title(context, !desktopActive),
                subtitle: Text(
                  desktopActive
                      ? 'Tap to play here'
                      : phone == null
                      ? 'Active'
                      : phone.playing
                      ? 'Playing'
                      : 'Paused',
                ),
                trailing: desktopActive ? null : _check,
                selected: !desktopActive,
                selectedColor: cs.onSurface,
                onTap: () async {
                  Navigator.of(sheet).pop();
                  if (desktopActive) {
                    final ok = await connect.playHere();
                    if (!ok) _toast(messenger, connect, 'Could not play here');
                  }
                },
              ),
              ListTile(
                key: const Key('device-desktop'),
                leading: const Icon(Icons.computer_rounded),
                title: Text(connect.desktopLabel),
                titleTextStyle: _title(context, desktopActive),
                subtitle: Text(
                  !connect.streamUp
                      ? 'Not connected'
                      : onlyHere
                      ? 'This book is only on this phone'
                      : desktopActive
                      ? (d!.playing ? 'Playing' : 'Paused')
                      : 'Connected · tap to switch',
                ),
                trailing: desktopActive ? _check : null,
                selected: desktopActive,
                selectedColor: cs.onSurface,
                enabled: connect.streamUp && !onlyHere,
                onTap: () async {
                  Navigator.of(sheet).pop();
                  if (!desktopActive && phone != null) {
                    final ok = await connect.transferToDesktop();
                    if (!ok) {
                      _toast(messenger, connect, 'Computer not connected');
                    }
                  }
                },
              ),
            ],
          );
        },
      ),
    ),
  );
}

const _check = Icon(Icons.check_rounded);

/// Active device: heavier title (the check mark carries it too, so colour is
/// never the only signal).
TextStyle? _title(BuildContext context, bool active) {
  final t =
      Theme.of(context).listTileTheme.titleTextStyle ??
      Theme.of(context).textTheme.bodyLarge;
  return active ? t?.copyWith(fontWeight: FontWeight.w700) : t;
}

void _toast(ScaffoldMessengerState? m, ConnectService c, String fallback) {
  m?.showSnackBar(SnackBar(content: Text(c.message ?? fallback)));
}
