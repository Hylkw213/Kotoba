import 'package:flutter/material.dart';

import '../logic/history.dart';
import '../logic/library_view.dart' show seriesLabel;
import '../protocol/models.dart';
import '../ui/ui.dart';
import '../theme/tokens.dart';
import 'cover.dart';

/// A library grid cell: 2:3 cover (4dp corners, soft shadow), the title on up
/// to two lines (titleSmall) and one muted meta line ("10%";
/// the api sends no author, so "Not started" is the last-resort line).
///
/// Sized by its parent (a grid cell); [DocCard.extentFor] gives the cell
/// height for a width so text scaling never clips.
class DocCard extends StatelessWidget {
  const DocCard({
    super.key,
    required this.doc,
    this.onTap,
    this.onLongPress,
    this.showSeries = false,
    this.selected,
    this.onPhone = false,
    this.onMore,
    this.status,
    this.longPressHint = 'select books',
  });

  /// What TalkBack says a long press does.
  final String longPressHint;
  final DocSummary doc;

  /// The book's menu (the "⋯" under the cover); none while selecting.
  final VoidCallback? onMore;

  /// What the computer is doing with the book ("Up next · #2", "Preparing
  /// 40%"), shown on the meta line in place of the reading progress.
  final String? status;

  /// The book plays without the computer: a small badge on the cover.
  final bool onPhone;

  final VoidCallback? onTap;
  final VoidCallback? onLongPress;

  /// Non-null while the library is in selection mode: a check badge on the
  /// cover, filled when this book is selected.
  final bool? selected;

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
    final cs = theme.colorScheme;
    final sel = selected;
    final still = MediaQuery.disableAnimationsOf(context);
    final card = InkWell(
      onTap: onTap,
      onLongPress: onLongPress,
      borderRadius: BorderRadius.circular(Radii.lg),
      child: LayoutBuilder(
        builder: (context, c) => Column(
          mainAxisSize: MainAxisSize.min,
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Stack(
              children: [
                AnimatedScale(
                  scale: sel == true ? 0.9 : 1,
                  duration: still
                      ? Duration.zero
                      : const Duration(milliseconds: 120),
                  child: CoverImage(
                    doc,
                    width: c.maxWidth,
                    height: c.maxWidth * 1.5,
                    shadow: true,
                  ),
                ),
                if (onPhone)
                  Positioned(
                    left: 6,
                    bottom: 6,
                    child: Semantics(
                      label: 'On this phone',
                      child: Container(
                        key: Key('on-phone-${doc.id}'),
                        decoration: BoxDecoration(
                          shape: BoxShape.circle,
                          color: cs.surface.withValues(alpha: 0.92),
                        ),
                        padding: const EdgeInsets.all(Space.s1),
                        child: Icon(
                          Icons.download_done_rounded,
                          size: 16,
                          color: cs.onSurface,
                        ),
                      ),
                    ),
                  ),
                if (sel != null)
                  Positioned(
                    top: 6,
                    right: 6,
                    // A white ring inside a thin dark keyline, so the badge
                    // reads on pale and dark covers alike.
                    child: DecoratedBox(
                      decoration: const BoxDecoration(
                        shape: BoxShape.circle,
                        border: Border.fromBorderSide(
                          // Stronger than the cover's own edges, so the ring
                          // still reads on a white cover.
                          BorderSide(color: Colors.black54, width: 1.5),
                        ),
                      ),
                      child: Container(
                        key: Key('select-badge-${doc.id}'),
                        decoration: BoxDecoration(
                          shape: BoxShape.circle,
                          color: sel ? cs.primary : Colors.black26,
                          border: Border.all(color: Colors.white, width: 2),
                        ),
                        padding: const EdgeInsets.all(Space.s1),
                        child: Icon(
                          Icons.check_rounded,
                          size: 18,
                          color: sel ? cs.onPrimary : Colors.transparent,
                        ),
                      ),
                    ),
                  ),
              ],
            ),
            const SizedBox(height: Space.s4),
            Text(
              ownDirection(doc.title),
              maxLines: 2,
              overflow: TextOverflow.ellipsis,
              style: theme.textTheme.titleSmall,
            ),
            const SizedBox(height: Space.s1),
            Padding(
              // Room for the "⋯" at the end of the line.
              padding: EdgeInsets.only(right: onMore == null ? 0 : Space.s9),
              child: Text(
                notReady ??
                    status ??
                    (showSeries ? seriesLabel(doc) : null) ??
                    shortProgress(doc),
                key: const Key('doc-history'),
                maxLines: 1,
                overflow: TextOverflow.ellipsis,
                style: muted,
              ),
            ),
          ],
        ),
      ),
    );
    // While selecting, TalkBack hears "selected / not selected" and what a
    // tap does; otherwise the card is a plain button.
    final semantic = Semantics(
      button: true,
      selected: sel,
      checked: sel,
      onTapHint: sel == null
          ? 'open'
          : sel
          ? 'remove from selection'
          : 'add to selection',
      onLongPressHint: sel == null && onLongPress != null
          ? longPressHint
          : null,
      child: card,
    );
    final more = onMore;
    if (more == null) return semantic;
    // The "⋯" sits at the end of the meta line; its touch area (44dp square)
    // reaches up over the end of the title. Aligned to the top so the
    // stack ends where the meta line does, not at the bottom of the cell.
    return Align(
      alignment: Alignment.topLeft,
      child: Stack(
        children: [
          semantic,
          Positioned(
            right: 0,
            bottom: 0,
            width: 44,
            height: 44,
            child: Tooltip(
              message: 'More options',
              child: Semantics(
                button: true,
                label: 'More options for ${doc.title}',
                excludeSemantics: true,
                child: InkResponse(
                  key: Key('book-more-${doc.id}'),
                  onTap: more,
                  radius: 20,
                  child: Align(
                    alignment: Alignment.bottomRight,
                    child: Icon(
                      Icons.more_horiz_rounded,
                      size: 18,
                      color: cs.onSurfaceVariant,
                    ),
                  ),
                ),
              ),
            ),
          ),
        ],
      ),
    );
  }
}
