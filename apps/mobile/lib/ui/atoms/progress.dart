import 'package:flutter/material.dart';
import '../../theme/tokens.dart';

/// How thick a [ProgressLine] is.
enum ProgressSize {
  /// 2: along the edge of a player bar.
  edge(2),

  /// 3: in a row, on a card, under the reading text.
  row(3),

  /// 4: a task the reader is waiting for ([TaskProgress]).
  task(4);

  const ProgressSize(this.height);
  final double height;
}

/// A thin bar: [value] from 0 to 1, or null while it isn't known how far it
/// is (it then just moves). Give it a [label] unless the same thing is next
/// to it as text.
class ProgressLine extends StatelessWidget {
  const ProgressLine({
    super.key,
    required this.value,
    this.size = ProgressSize.row,
    this.label,
  });
  final double? value;
  final ProgressSize size;
  final String? label;

  @override
  Widget build(BuildContext context) {
    final cs = Theme.of(context).colorScheme;
    final v = value?.clamp(0.0, 1.0);
    final edge = size == ProgressSize.edge;
    return LinearProgressIndicator(
      value: v,
      minHeight: size.height,
      borderRadius: edge ? null : BorderRadius.circular(Radii.xs),
      // The bars it lies on are tinted, so the track is see-through there.
      backgroundColor: edge ? cs.onSurface.withValues(alpha: 0.12) : null,
      semanticsLabel: label,
      semanticsValue: label == null || v == null
          ? null
          : '${(v * 100).round()}%',
    );
  }
}

/// A spinner in the middle of what is being loaded. [inset] when it stands
/// in a list or a sheet instead of filling a page.
class Loading extends StatelessWidget {
  const Loading({super.key, this.inset = false});
  final bool inset;

  @override
  Widget build(BuildContext context) => Padding(
    padding: inset ? const EdgeInsets.all(Space.s10) : EdgeInsets.zero,
    child: const Center(child: CircularProgressIndicator()),
  );
}
