import 'package:flutter/material.dart';

import '../logic/history.dart';
import '../protocol/models.dart';
import 'cover.dart';

/// A compact library row: cover, title (up to 2 lines), one meta line
/// ("10% · 15 min ago") and a thin progress bar. About nine fit on a screen.
class DocCard extends StatelessWidget {
  const DocCard({super.key, required this.doc, this.now, this.onTap});
  final DocSummary doc;

  /// Clock for the relative time (tests); defaults to now.
  final DateTime? now;
  final VoidCallback? onTap;

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final muted = theme.textTheme.bodySmall?.copyWith(
      color: theme.colorScheme.onSurfaceVariant,
    );
    final String? notReady = doc.isReady
        ? null
        : doc.status == 'error' || doc.status == 'failed'
        ? 'Could not be prepared on your computer'
        : 'Preparing on your computer…';
    final fraction = isFinished(doc)
        ? 1.0
        : (doc.readingProgress ?? 0).clamp(0.0, 1.0);
    return InkWell(
      onTap: onTap,
      child: Padding(
        padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 4),
        child: Row(
          crossAxisAlignment: CrossAxisAlignment.center,
          children: [
            SizedBox(
              width: 48,
              child: Center(
                child: CoverImage(doc, width: 48, height: 72, natural: true),
              ),
            ),
            const SizedBox(width: 12),
            Expanded(
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Text(
                    doc.title,
                    maxLines: 2,
                    overflow: TextOverflow.ellipsis,
                    style: theme.textTheme.titleSmall,
                  ),
                  const SizedBox(height: 2),
                  Text(
                    notReady ?? compactHistoryLine(doc, now ?? DateTime.now()),
                    key: const Key('doc-history'),
                    maxLines: 1,
                    overflow: TextOverflow.ellipsis,
                    style: muted,
                  ),
                  if (notReady == null) ...[
                    const SizedBox(height: 6),
                    ClipRRect(
                      borderRadius: BorderRadius.circular(2),
                      child: LinearProgressIndicator(
                        key: const Key('doc-progress'),
                        value: fraction,
                        minHeight: 3,
                      ),
                    ),
                  ],
                ],
              ),
            ),
          ],
        ),
      ),
    );
  }
}
