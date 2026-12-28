import 'package:flutter/material.dart';
import '../../theme/tokens.dart';

/// An icon button with a set touch size: [size] 48 (the default, an app
/// bar or a row) or 44 (the player's transport row, where five sit side by
/// side). [iconSize] for a larger glyph.
class TouchIconButton extends StatelessWidget {
  const TouchIconButton({
    super.key,
    required this.icon,
    required this.tooltip,
    required this.onPressed,
    this.size = 48,
    this.iconSize,
  });

  final Widget icon;
  final String tooltip;
  final VoidCallback? onPressed;
  final double size;
  final double? iconSize;

  @override
  Widget build(BuildContext context) => IconButton(
    tooltip: tooltip,
    iconSize: iconSize,
    style: IconButton.styleFrom(minimumSize: Size(size, size)),
    icon: icon,
    onPressed: onPressed,
  );
}

/// A text button that deletes or removes something, in the error colour
/// (Delete under a bookmark's note).
class DangerTextButton extends StatelessWidget {
  const DangerTextButton({
    super.key,
    required this.onPressed,
    required this.child,
  });

  final VoidCallback? onPressed;
  final Widget child;

  @override
  Widget build(BuildContext context) => TextButton(
    style: TextButton.styleFrom(
      foregroundColor: Theme.of(context).colorScheme.error,
    ),
    onPressed: onPressed,
    child: child,
  );
}

/// One of a few full-width options to pick between (which place to continue
/// from): left-aligned, filled when [selected], outlined otherwise.
class OptionButton extends StatelessWidget {
  const OptionButton({
    super.key,
    required this.selected,
    required this.onPressed,
    required this.child,
  });

  final bool selected;
  final VoidCallback? onPressed;
  final Widget child;

  static const _style = ButtonStyle(
    alignment: Alignment.centerLeft,
    padding: WidgetStatePropertyAll(
      EdgeInsets.symmetric(horizontal: Space.s6, vertical: Space.s4),
    ),
  );

  @override
  Widget build(BuildContext context) => SizedBox(
    width: double.infinity,
    child: selected
        ? FilledButton.tonal(onPressed: onPressed, style: _style, child: child)
        : OutlinedButton(onPressed: onPressed, style: _style, child: child),
  );
}
