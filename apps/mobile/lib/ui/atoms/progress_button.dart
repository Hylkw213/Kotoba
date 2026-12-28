import 'package:flutter/material.dart';

/// How far a [ProgressButton]'s ring is when that isn't known: it spins.
const progressUnknown = -1.0;

/// Netflix-style download button: [icon] in a circle before it starts, then a
/// ring filling with [value] (0 to 1, or [progressUnknown]).
class ProgressButton extends StatelessWidget {
  const ProgressButton({
    super.key,
    required this.tooltip,
    required this.icon,
    required this.onPressed,
    this.value,
    this.what = 'done',
  });
  final String tooltip;
  final IconData icon;
  final VoidCallback onPressed;
  final double? value;

  /// After the percentage, for a screen reader: "40% on this phone".
  final String what;

  @override
  Widget build(BuildContext context) {
    final cs = Theme.of(context).colorScheme;
    final v = value;
    final known = v != null && v != progressUnknown;
    return Semantics(
      value: known ? '${(v.clamp(0.0, 1.0) * 100).floor()}% $what' : null,
      child: IconButton(
        tooltip: tooltip,
        onPressed: onPressed,
        icon: SizedBox.square(
          dimension: 30,
          child: Stack(
            alignment: Alignment.center,
            children: [
              if (v == null)
                DecoratedBox(
                  decoration: BoxDecoration(
                    shape: BoxShape.circle,
                    border: Border.all(color: cs.onSurfaceVariant, width: 1.5),
                  ),
                  child: const SizedBox.expand(),
                )
              else
                SizedBox.expand(
                  child: CircularProgressIndicator(
                    value: known ? v.clamp(0.0, 1.0) : null,
                    strokeWidth: 2.5,
                  ),
                ),
              Icon(icon, size: 16),
            ],
          ),
        ),
      ),
    );
  }
}
