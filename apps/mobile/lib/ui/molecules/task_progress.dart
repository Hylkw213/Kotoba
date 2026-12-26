import 'package:flutter/material.dart';
import '../../theme/tokens.dart';

/// What is being done, and how far it is: [label] over a bar. The bar only
/// moves when it isn't known how far ([fraction] null).
class TaskProgress extends StatelessWidget {
  const TaskProgress({super.key, required this.label, this.fraction});
  final String label;
  final double? fraction;

  @override
  Widget build(BuildContext context) {
    final f = fraction?.clamp(0.0, 1.0);
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      mainAxisSize: MainAxisSize.min,
      children: [
        Text(
          f == null ? label : '$label ${(f * 100).floor()}%',
          style: Theme.of(context).textTheme.bodyMedium,
        ),
        const SizedBox(height: 8),
        LinearProgressIndicator(
          value: f,
          minHeight: 4,
          borderRadius: BorderRadius.circular(Radii.xs),
          semanticsLabel: label,
        ),
      ],
    );
  }
}
