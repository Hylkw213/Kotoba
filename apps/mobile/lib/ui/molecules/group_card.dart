import 'package:flutter/material.dart';
import '../../theme/tokens.dart';

/// The quiet rounded box around things that belong together: a group of
/// settings (its `ListTile`s get muted subtitles), the books being prepared.
class GroupCard extends StatelessWidget {
  const GroupCard({super.key, required this.children, this.strong = false});

  /// A shade darker: the one card that stands out on its page.
  final bool strong;
  final List<Widget> children;

  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context);
    return Material(
      color: strong
          ? t.colorScheme.surfaceContainer
          : t.colorScheme.surfaceContainerLow,
      borderRadius: BorderRadius.circular(Radii.xl),
      clipBehavior: Clip.antiAlias,
      child: ListTileTheme(
        data: ListTileThemeData(
          subtitleTextStyle: t.textTheme.bodyMedium?.copyWith(
            color: t.colorScheme.onSurfaceVariant,
          ),
        ),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: children,
        ),
      ),
    );
  }
}
