import 'package:flutter/material.dart';

/// The skip button icon for [seconds] (10, 15, 30, 45 or 60): the matching
/// Material icon where one exists (10, 30), else the plain circular arrow
/// with the number drawn small in its centre.
class SkipIcon extends StatelessWidget {
  const SkipIcon({super.key, required this.seconds, required this.forward});
  final int seconds;
  final bool forward;

  @override
  Widget build(BuildContext context) {
    switch (seconds) {
      case 10:
        return Icon(
          forward ? Icons.forward_10_rounded : Icons.replay_10_rounded,
        );
      case 30:
        return Icon(
          forward ? Icons.forward_30_rounded : Icons.replay_30_rounded,
        );
    }
    final size = IconTheme.of(context).size ?? 24;
    return Stack(
      alignment: Alignment.center,
      children: [
        // The forward arrow is the back one mirrored, so both keep the open
        // circle the number sits in.
        Transform.flip(
          key: Key(forward ? 'skip-icon-forward' : 'skip-icon-back'),
          flipX: forward,
          child: const Icon(Icons.replay_rounded),
        ),
        Padding(
          padding: EdgeInsets.only(top: size * 0.08),
          child: Text(
            '$seconds',
            key: const Key('skip-icon-number'),
            // Sized to the icon, not the reader's font size: it must fit
            // inside the arrow's circle.
            textScaler: TextScaler.noScaling,
            style: TextStyle(
              fontSize: size * 0.34,
              fontWeight: FontWeight.w700,
              height: 1,
              color: IconTheme.of(context).color,
            ),
          ),
        ),
      ],
    );
  }
}
