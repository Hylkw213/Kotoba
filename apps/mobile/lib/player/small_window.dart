import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';

import '../widgets/cover.dart';
import 'player_controller.dart';
import 'read_along_model.dart';
import 'read_along_view.dart';
import 'when_changed.dart';
import '../ui/ui.dart';
import '../theme/tokens.dart';

/// The app's one small floating window (Android picture-in-picture).
final smallWindow = SmallWindow();

/// Android shrinks the app into a floating window when it is left while a
/// book plays with its text on screen. This tells Android when to do that,
/// and the app ([SmallWindowHost]) when it is that window.
class SmallWindow extends ChangeNotifier {
  static const _channel = MethodChannel('app.kotoba.companion/small_window');

  /// The app is the small window right now.
  bool get active => _active;
  bool _active = false;

  /// The book shown in it: the open player's.
  PlayerController? get controller => _controller;
  PlayerController? _controller;
  Object? _owner;
  (bool, bool)? _sent;
  bool _listening = false;

  /// The player screen [owner] shows [c]; with [auto], leaving the app now
  /// opens the small window. Called on every build: only changes are sent.
  void attach(Object owner, PlayerController c, {required bool auto}) {
    if (!_listening) {
      _listening = true;
      _channel.setMethodCallHandler(_onCall);
    }
    _owner = owner;
    _controller = c;
    _update(auto, c.playing);
  }

  /// [owner]'s screen closed (ignored when another one took over).
  void detach(Object owner) {
    if (!identical(owner, _owner)) return;
    _owner = _controller = null;
    _update(false, false);
  }

  void _update(bool auto, bool playing) {
    if (_sent == (auto, playing)) return;
    _sent = (auto, playing);
    unawaited(
      _channel
          .invokeMethod<void>('update', {'auto': auto, 'playing': playing})
          // Not Android (Linux dev build, tests): there is no such window.
          .catchError((Object _) {}),
    );
  }

  Future<void> _onCall(MethodCall call) async {
    final c = _controller;
    switch (call.method) {
      case 'onMode':
        final on = call.arguments == true;
        if (on == _active) return;
        _active = on;
        notifyListeners();
      case 'onAction':
        switch (call.arguments) {
          case 'play':
            await c?.play();
          case 'pause':
            await c?.pause();
        }
    }
  }
}

/// Wraps the whole app: shows [child] normally, and only the text being read
/// while the app is the small window. [child] stays alive underneath at its
/// full size, so coming back finds every screen as it was left.
class SmallWindowHost extends StatefulWidget {
  const SmallWindowHost({super.key, required this.child});
  final Widget child;

  @override
  State<SmallWindowHost> createState() => _SmallWindowHostState();
}

class _SmallWindowHostState extends State<SmallWindowHost> {
  MediaQueryData? _full;

  @override
  Widget build(BuildContext context) {
    final now = MediaQuery.of(context);
    return ListenableBuilder(
      listenable: smallWindow,
      builder: (context, _) {
        final small = smallWindow.active;
        if (!small) _full = now;
        final full = _full ?? now;
        final size = small ? full.size : null;
        return Stack(
          fit: StackFit.expand,
          children: [
            Offstage(
              offstage: small,
              child: TickerMode(
                enabled: !small,
                child: OverflowBox(
                  alignment: Alignment.topLeft,
                  minWidth: size?.width,
                  maxWidth: size?.width,
                  minHeight: size?.height,
                  maxHeight: size?.height,
                  child: MediaQuery(data: full, child: widget.child),
                ),
              ),
            ),
            if (small) const SmallPlayer(),
          ],
        );
      },
    );
  }
}

/// What the small window shows: the text following the voice and a thin
/// progress line; the cover and title while there is no text. Android draws
/// the buttons over it when it is tapped.
class SmallPlayer extends StatelessWidget {
  const SmallPlayer({super.key});

  @override
  Widget build(BuildContext context) {
    final cs = Theme.of(context).colorScheme;
    final c = smallWindow.controller;
    return Material(
      key: const Key('small-player'),
      color: cs.surface,
      child: c == null
          ? const SizedBox.expand()
          : MediaQuery.withClampedTextScaling(
              maxScaleFactor: 1.3,
              child: Column(
                children: [
                  Expanded(child: _content(context, c)),
                  WhenChanged(
                    listenable: c,
                    keyOf: () => c.durationMs > 0
                        ? c.positionMs * 1000 ~/ c.durationMs
                        : 0,
                    builder: (context) => ProgressLine(
                      value: c.durationMs > 0
                          ? (c.positionMs / c.durationMs).clamp(0.0, 1.0)
                          : 0,
                      size: ProgressSize.edge,
                    ),
                  ),
                ],
              ),
            ),
    );
  }

  Widget _content(BuildContext context, PlayerController c) {
    final text = c.readAlong;
    if (text == null) return _Title(c);
    return ListenableBuilder(
      listenable: text,
      builder: (context, _) => text.status == TextStatus.ready
          ? ReadAlongView(controller: c, small: true)
          : _Title(c),
    );
  }
}

class _Title extends StatelessWidget {
  const _Title(this.c);
  final PlayerController c;

  @override
  Widget build(BuildContext context) => Padding(
    padding: const EdgeInsets.all(Space.s6),
    child: Row(
      children: [
        CoverImage.id(c.download.docId, width: 48, height: 72, natural: true),
        const SizedBox(width: Space.s6),
        Expanded(
          child: Text(
            ownDirection(c.download.docTitle),
            maxLines: 3,
            overflow: TextOverflow.ellipsis,
            style: Theme.of(context).textTheme.titleSmall,
          ),
        ),
      ],
    ),
  );
}
