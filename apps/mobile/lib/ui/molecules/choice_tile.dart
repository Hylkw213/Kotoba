import 'package:flutter/material.dart';
import '../../theme/tokens.dart';

/// A settings row that picks one of a few [options]: its name, the chosen
/// one muted at the end, and a menu of them on a tap anywhere on the row.
class ChoiceTile<T> extends StatefulWidget {
  const ChoiceTile({
    super.key,
    required this.title,
    required this.options,
    required this.value,
    required this.onChanged,
    this.subtitle,
    this.leading,
  });
  final String title;
  final String? subtitle;
  final Widget? leading;

  /// Each value and what it is called, in the order of the menu.
  final Map<T, String> options;

  /// One not in [options] shows no choice.
  final T value;
  final ValueChanged<T> onChanged;

  @override
  State<ChoiceTile<T>> createState() => _ChoiceTileState<T>();
}

class _ChoiceTileState<T> extends State<ChoiceTile<T>> {
  final _menu = MenuController();

  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context);
    final muted = t.colorScheme.onSurfaceVariant;
    final subtitle = widget.subtitle;
    return ListTile(
      leading: widget.leading,
      title: Text(widget.title),
      subtitle: subtitle == null ? null : Text(subtitle),
      onTap: () => _menu.isOpen ? _menu.close() : _menu.open(),
      trailing: MenuAnchor(
        controller: _menu,
        menuChildren: [
          for (final o in widget.options.entries)
            Semantics(
              selected: o.key == widget.value,
              child: MenuItemButton(
                leadingIcon: Icon(
                  Icons.check_rounded,
                  color: o.key == widget.value ? null : Colors.transparent,
                ),
                onPressed: () => widget.onChanged(o.key),
                child: Text(o.value),
              ),
            ),
        ],
        // Back closes the open menu, not the page under it.
        builder: (context, menu, _) => PopScope(
          canPop: !menu.isOpen,
          onPopInvokedWithResult: (didPop, _) {
            if (!didPop) menu.close();
          },
          child: Row(
            mainAxisSize: MainAxisSize.min,
            children: [
              Text(
                widget.options[widget.value] ?? '',
                style: t.textTheme.bodyMedium?.copyWith(color: muted),
              ),
              const SizedBox(width: Space.s2),
              Icon(Icons.unfold_more_rounded, size: 20, color: muted),
            ],
          ),
        ),
      ),
    );
  }
}
