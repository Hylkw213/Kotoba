import 'package:flutter/material.dart';

import 'logic/skip.dart';

/// The skip button icon: the circular arrow with the seconds ([skipSeconds])
/// drawn small in its centre.
class SkipIcon extends StatelessWidget {
  const SkipIcon({super.key, required this.forward});
  final bool forward;

  @override
  Widget build(BuildContext context) {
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
            '$skipSeconds',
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
