import 'package:flutter/material.dart';
import '../../theme/tokens.dart';

/// A heading and, muted beside it, how many there are.
class SectionTitle extends StatelessWidget {
  const SectionTitle(
    this.text, {
    super.key,
    this.count,
    this.small = false,
    this.maxLines = 1,
  });
  final String text;
  final int? count;

  /// A muted label over a group (settings) instead of a title.
  final bool small;
  final int maxLines;

  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context);
    final muted = t.colorScheme.onSurfaceVariant;
    final style = small
        ? t.textTheme.labelLarge?.copyWith(color: muted)
        : t.textTheme.titleMedium?.copyWith(fontWeight: FontWeight.w600);
    return Semantics(
      header: true,
      child: Row(
        mainAxisSize: MainAxisSize.min,
        crossAxisAlignment: CrossAxisAlignment.baseline,
        textBaseline: TextBaseline.alphabetic,
        children: [
          Flexible(
            child: Text(
              text,
              maxLines: maxLines,
              overflow: TextOverflow.ellipsis,
              style: style,
            ),
          ),
          if (count != null) ...[
            const SizedBox(width: Space.s3),
            Text(
              '$count',
              style: style?.copyWith(
                fontWeight: FontWeight.w400,
                color: muted,
                fontFeatures: const [FontFeature.tabularFigures()],
              ),
            ),
          ],
        ],
      ),
    );
  }
}

/// The heading over a part of a page, with the room it needs around it.
/// - default: a title (a shelf of books, a step of a form).
/// - [small]: a muted label over a group (settings).
/// - [rule]: a title with a line running to [trailing] (Downloads).
class SectionHeader extends StatelessWidget {
  const SectionHeader(
    this.text, {
    super.key,
    this.count,
    this.small = false,
    this.rule = false,
    this.trailing,
    this.inset = Space.s7,
  }) : assert(trailing == null || rule, 'trailing goes at the end of a rule');
  final String text;
  final int? count;
  final bool small;
  final bool rule;

  /// At the end of the rule: a total, in muted small text.
  final Widget? trailing;

  /// The room at both sides: the page's own.
  final double inset;

  @override
  Widget build(BuildContext context) {
    final around = EdgeInsets.fromLTRB(
      inset,
      small || rule ? Space.s9 : Space.s7,
      inset,
      rule ? Space.s2 : Space.s4,
    );
    if (!rule) {
      return Padding(
        padding: around,
        child: Align(
          alignment: AlignmentDirectional.centerStart,
          child: SectionTitle(text, count: count, small: small, maxLines: 2),
        ),
      );
    }
    final t = Theme.of(context);
    final muted = t.textTheme.bodySmall?.copyWith(
      color: t.colorScheme.onSurfaceVariant,
    );
    // Large text: the title on its own line, the total under it (side by
    // side both would be cut to a few letters).
    if (MediaQuery.textScalerOf(context).scale(1) > 1.3) {
      return Padding(
        padding: around,
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            SectionTitle(text, count: count, small: small, maxLines: 2),
            if (trailing != null)
              DefaultTextStyle.merge(style: muted, child: trailing!),
          ],
        ),
      );
    }
    return Padding(
      padding: around,
      child: LayoutBuilder(
        builder: (context, box) => Row(
          children: [
            // The title and the total take what they need (capped, so they
            // always fit); the rule fills the rest between them.
            ConstrainedBox(
              constraints: BoxConstraints(maxWidth: box.maxWidth * 0.55),
              child: SectionTitle(text, count: count, small: small),
            ),
            const SizedBox(width: Space.s6),
            const Expanded(child: Divider(height: 1)),
            if (trailing != null) ...[
              const SizedBox(width: Space.s6),
              ConstrainedBox(
                constraints: BoxConstraints(maxWidth: box.maxWidth * 0.35),
                child: DefaultTextStyle.merge(
                  style: muted,
                  maxLines: 1,
                  overflow: TextOverflow.ellipsis,
                  child: trailing!,
                ),
              ),
            ],
          ],
        ),
      ),
    );
  }
}
