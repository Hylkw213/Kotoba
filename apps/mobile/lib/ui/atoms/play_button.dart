import 'package:flutter/material.dart';

/// The round, filled play/pause button: the mini player, the player screen,
/// the computer's remote. [busy] shows a spinner in it (while loading it
/// stays filled even when [onPressed] is null). [large] is the player
/// screen's 56px one; otherwise it is 48px.
class PlayButton extends StatelessWidget {
  const PlayButton({
    super.key,
    required this.playing,
    required this.onPressed,
    this.busy = false,
    this.large = false,
  });

  final bool playing;
  final bool busy;
  final bool large;
  final VoidCallback? onPressed;

  @override
  Widget build(BuildContext context) {
    final cs = Theme.of(context).colorScheme;
    final spinner = large ? 26.0 : 22.0;
    return IconButton.filled(
      tooltip: playing ? 'Pause' : 'Play',
      iconSize: large ? 32 : null,
      style: IconButton.styleFrom(
        fixedSize: large ? const Size(56, 56) : null,
        minimumSize: large ? null : const Size(48, 48),
        disabledBackgroundColor: busy ? cs.primary : null,
        disabledForegroundColor: busy ? cs.onPrimary : null,
      ),
      icon: busy
          ? SizedBox(
              width: spinner,
              height: spinner,
              child: CircularProgressIndicator(
                strokeWidth: large ? 3 : 2.5,
                color: cs.onPrimary,
              ),
            )
          : Icon(playing ? Icons.pause_rounded : Icons.play_arrow_rounded),
      onPressed: onPressed,
    );
  }
}
