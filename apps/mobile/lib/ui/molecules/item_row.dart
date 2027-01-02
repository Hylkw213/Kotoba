import 'package:flutter/material.dart';
import '../../theme/tokens.dart';
import '../atoms/own_direction.dart';

/// A line about one book in a list: its cover (40 by 60), the title over one
/// quiet line, then on the right what is going on ([side]) and the row's own
/// button ([trailing]).
class ItemRow extends StatelessWidget {
  const ItemRow({
    super.key,
    required this.cover,
    required this.title,
    this.meta,
    this.metaKey,
    this.lines = const [],
    this.side = const [],
    this.trailing,
    this.onTap,
    this.onLongPress,
    this.inset = Space.s7,
  });

  /// The cover's size in every row.
  static const coverWidth = 40.0;
  static const coverHeight = 60.0;

  final Widget cover;
  final String title;

  /// The quiet line: "Jane Austen · 8 min left".
  final String? meta;
  final Key? metaKey;

  /// Anything more under the quiet line (details, errors, buttons).
  final List<Widget> lines;

  /// Right of the text: a bar, a place in line. Under it with a large font,
  /// where it would leave the text a letter's width.
  final List<Widget> side;
  final Widget? trailing;
  final VoidCallback? onTap;
  final VoidCallback? onLongPress;

  /// The room at both sides: the page's own, less inside a card.
  final double inset;

  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context).textTheme;
    final muted = t.bodySmall?.copyWith(
      color: Theme.of(context).colorScheme.onSurfaceVariant,
      fontFeatures: const [FontFeature.tabularFigures()],
    );
    final large = MediaQuery.textScalerOf(context).scale(10) > 13;
    return InkWell(
      onTap: onTap,
      onLongPress: onLongPress,
      child: ConstrainedBox(
        constraints: const BoxConstraints(minHeight: 76),
        child: Padding(
          padding: EdgeInsets.fromLTRB(
            inset,
            Space.s4,
            trailing == null ? inset : Space.s2,
            Space.s4,
          ),
          child: Row(
            children: [
              cover,
              const SizedBox(width: Space.s7),
              Expanded(
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  mainAxisSize: MainAxisSize.min,
                  children: [
                    Text(
                      ownDirection(title),
                      maxLines: 2,
                      overflow: TextOverflow.ellipsis,
                      style: t.titleSmall?.copyWith(
                        fontWeight: FontWeight.w600,
                      ),
                    ),
                    if (meta case final m? when m.isNotEmpty) ...[
                      const SizedBox(height: Space.s1),
                      // Wraps: a status must stay readable at any size.
                      Text(
                        m,
                        key: metaKey,
                        maxLines: large ? 8 : 3,
                        overflow: TextOverflow.ellipsis,
                        style: muted,
                      ),
                    ],
                    if (lines.isNotEmpty) const SizedBox(height: Space.s1),
                    for (final l in lines)
                      DefaultTextStyle.merge(style: muted, child: l),
                    if (large)
                      for (final s in side) ...[
                        const SizedBox(height: Space.s2),
                        DefaultTextStyle.merge(style: muted, child: s),
                      ],
                  ],
                ),
              ),
              if (!large)
                for (final s in side) ...[
                  const SizedBox(width: Space.s6),
                  DefaultTextStyle.merge(style: muted, child: s),
                ],
              if (trailing != null) ...[
                const SizedBox(width: Space.s2),
                trailing!,
              ],
            ],
          ),
        ),
      ),
    );
  }
}

/// What a sheet of actions is about, at its top: the cover (44 by 66), the
/// title, and [lines] under it in muted text.
class ItemHeader extends StatelessWidget {
  const ItemHeader({
    super.key,
    required this.cover,
    required this.title,
    this.lines = const [],
  });
  static const coverWidth = 44.0;
  static const coverHeight = 66.0;

  final Widget cover;
  final String title;
  final List<Widget> lines;

  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context);
    return Padding(
      padding: const EdgeInsets.fromLTRB(Space.s9, 0, Space.s9, Space.s6),
      child: Row(
        children: [
          cover,
          const SizedBox(width: Space.s7),
          Expanded(
            child: DefaultTextStyle.merge(
              style: t.textTheme.bodyMedium?.copyWith(
                color: t.colorScheme.onSurfaceVariant,
              ),
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Text(
                    ownDirection(title),
                    maxLines: 2,
                    overflow: TextOverflow.ellipsis,
                    style: t.textTheme.titleMedium,
                  ),
                  for (final l in lines) ...[
                    const SizedBox(height: Space.s1),
                    l,
                  ],
                ],
              ),
            ),
          ),
        ],
      ),
    );
  }
}
