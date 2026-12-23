import 'package:flutter/material.dart';

import '../widgets/skeleton.dart';

/// Skeleton lines standing in for the book text while it loads.
class TextSkeleton extends StatelessWidget {
  const TextSkeleton({super.key});

  @override
  Widget build(BuildContext context) {
    const widths = [1.0, 0.96, 0.9, 1.0, 0.6, 0, 1.0, 0.94, 0.98, 0.7];
    return Padding(
      key: const Key('text-loading'),
      padding: const EdgeInsets.fromLTRB(24, 24, 24, 0),
      child: LayoutBuilder(
        builder: (context, box) => SingleChildScrollView(
          physics: const NeverScrollableScrollPhysics(),
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              for (final w in widths)
                Padding(
                  padding: const EdgeInsets.only(bottom: 14),
                  child: w == 0
                      ? const SizedBox(height: 14)
                      : SkeletonLine(width: box.maxWidth * w, height: 14),
                ),
            ],
          ),
        ),
      ),
    );
  }
}
