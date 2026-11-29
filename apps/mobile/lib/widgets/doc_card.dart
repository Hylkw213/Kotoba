import 'package:flutter/material.dart';

import '../logic/history.dart';
import '../logic/library_view.dart' show seriesLabel;
import '../protocol/models.dart';
import 'cover.dart';

/// A library grid cell: 2:3 cover (4dp corners, soft shadow), the title on up
/// to two lines (titleSmall) and one muted meta line ("10% · 15 min ago";
/// the api sends no author, so "Not started" is the last-resort line).
///
/// Sized by its parent (a grid cell); [DocCard.extentFor] gives the cell
/// height for a width so text scaling never clips.
class DocCard extends StatelessWidget {
  const DocCard({
    super.key,
    required this.doc,
    this.now,
    this.onTap,
    this.showSeries = false,
  });
  final DocSummary doc;

  /// Clock for the relative time (tests); defaults to now.
  final DateTime? now;
  final VoidCallback? onTap;

  /// In the author / series groupings the meta line says "Book 2 of Saga"
  /// for books in a series.
  final bool showSeries;

  /// Height of a cell [width] wide at the current text scale.
  static double extentFor(BuildContext context, double width) {
    final tt = Theme.of(context).textTheme;
    final sc = MediaQuery.textScalerOf(context);
    final line1 = sc.scale(tt.titleSmall?.fontSize ?? 14) * 1.5 * 2;
    final line2 = sc.scale(tt.bodySmall?.fontSize ?? 12) * 1.5;
    return width * 1.5 + 8 + line1 + 2 + line2 + 4;
  }

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final muted = theme.textTheme.bodySmall?.copyWith(
      color: theme.colorScheme.onSurfaceVariant,
    );
    final String? notReady = doc.isReady
        ? null
        : doc.status == 'error' || doc.status == 'failed'
        ? 'Could not be prepared'
        : 'Preparing…';
    return InkWell(
      onTap: onTap,
      borderRadius: BorderRadius.circular(8),
      child: LayoutBuilder(
        builder: (context, c) => Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            CoverImage(
              doc,
              width: c.maxWidth,
              height: c.maxWidth * 1.5,
              shadow: true,
            ),
            const SizedBox(height: 8),
            Text(
              doc.title,
              maxLines: 2,
              overflow: TextOverflow.ellipsis,
              style: theme.textTheme.titleSmall,
            ),
            const SizedBox(height: 2),
            Text(
              notReady ??
                  (showSeries ? seriesLabel(doc) : null) ??
                  compactHistoryLine(doc, now ?? DateTime.now()),
              key: const Key('doc-history'),
              maxLines: 1,
              overflow: TextOverflow.ellipsis,
              style: muted,
            ),
          ],
        ),
      ),
    );
  }
}
