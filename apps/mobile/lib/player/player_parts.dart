import 'package:flutter/material.dart';

import '../deps.dart';
import '../widgets/skeleton.dart';
import '../theme/tokens.dart';
import 'player_controller.dart';

/// The book's language, as far as the phone knows.
String? bookLanguage(Deps? deps, PlayerController c) =>
    c.knownDoc?.language ??
    deps?.downloads.texts.doc(c.download.docId)?.language;

/// Skeleton lines standing in for the book text while it loads.
class TextSkeleton extends StatelessWidget {
  const TextSkeleton({super.key});

  @override
  Widget build(BuildContext context) {
    const widths = [1.0, 0.96, 0.9, 1.0, 0.6, 0, 1.0, 0.94, 0.98, 0.7];
    return Padding(
      key: const Key('text-loading'),
      padding: const EdgeInsets.fromLTRB(Space.s9, Space.s9, Space.s9, 0),
      child: LayoutBuilder(
        builder: (context, box) => SingleChildScrollView(
          physics: const NeverScrollableScrollPhysics(),
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              for (final w in widths)
                Padding(
                  padding: const EdgeInsets.only(bottom: Space.s6),
                  child: w == 0
                      ? const SizedBox(height: Space.s6)
                      : SkeletonLine(width: box.maxWidth * w, height: 14),
                ),
            ],
          ),
        ),
      ),
    );
  }
}
