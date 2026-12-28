import 'package:flutter/material.dart';

/// Hear a voice: play, stop while it speaks, a spinner while it loads.
class SampleButton extends StatelessWidget {
  const SampleButton({
    super.key,
    required this.name,
    required this.playing,
    required this.loading,
    required this.onPressed,
  });
  final String name;
  final bool playing;

  /// It was asked to play and there is no sound yet.
  final bool loading;
  final VoidCallback? onPressed;

  @override
  Widget build(BuildContext context) => IconButton(
    tooltip: '${playing ? 'Stop' : 'Play'} $name',
    icon: playing && loading
        ? const SizedBox.square(
            dimension: 20,
            child: CircularProgressIndicator(strokeWidth: 2),
          )
        : Icon(playing ? Icons.stop_rounded : Icons.play_arrow_rounded),
    onPressed: onPressed,
  );
}
