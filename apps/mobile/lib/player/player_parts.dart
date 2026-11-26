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

/// An inline M3-style banner: a message on a tonal container with an
/// optional action (e.g. "Try again").
class PlayerBanner extends StatelessWidget {
  const PlayerBanner({
    super.key,
    required this.message,
    this.icon = Icons.info_outline_rounded,
    this.isError = false,
    this.actionLabel,
    this.onAction,
  });
  final String message;
  final IconData icon;
  final bool isError;
  final String? actionLabel;
  final VoidCallback? onAction;

  @override
  Widget build(BuildContext context) {
    final cs = Theme.of(context).colorScheme;
    final bg = isError ? cs.errorContainer : cs.surfaceContainerHigh;
    final fg = isError ? cs.onErrorContainer : cs.onSurface;
    return Semantics(
      liveRegion: true,
      child: Container(
        margin: const EdgeInsets.fromLTRB(16, 4, 16, 4),
        padding: const EdgeInsets.fromLTRB(16, 8, 8, 8),
        decoration: BoxDecoration(
          color: bg,
          borderRadius: BorderRadius.circular(12),
        ),
        child: Row(
          children: [
            Icon(icon, color: fg, size: 20),
            const SizedBox(width: 12),
            Expanded(
              child: Text(
                message,
                style: Theme.of(
                  context,
                ).textTheme.bodyMedium?.copyWith(color: fg),
              ),
            ),
            if (actionLabel != null)
              TextButton(
                key: const Key('banner-action'),
                style: TextButton.styleFrom(
                  foregroundColor: fg,
                  minimumSize: const Size(48, 48),
                ),
                onPressed: onAction,
                child: Text(actionLabel!),
              ),
          ],
        ),
      ),
    );
  }
}
