import 'package:flutter/material.dart';

import '../ui/ui.dart';
import 'learner_listening.dart';
import 'logic/pacing.dart';

/// Says the sentence again slowly, pressed once more word by word (#325).
class TurtleButton extends StatelessWidget {
  const TurtleButton({super.key, required this.listening});
  final LearnerListening listening;

  @override
  Widget build(BuildContext context) => ValueListenableBuilder(
    valueListenable: listening.turtle,
    builder: (context, turtle, _) => TouchIconButton(
      key: const Key('turtle'),
      tooltip: turtle?.how == Turtle.slow
          ? 'Say it word by word'
          : 'Say this sentence again slowly',
      iconSize: 30,
      size: 44,
      icon: TurtleIcon(active: turtle != null),
      onPressed: listening.saySlowly,
    ),
  );
}
