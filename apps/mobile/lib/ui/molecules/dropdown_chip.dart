import 'package:flutter/material.dart';
import '../../theme/tokens.dart';

/// One choice of a [DropdownChip]: its [label] on the chip and in the menu,
/// a [description] under it in the menu, and a [count] after it.
class DropdownChipOption<T> {
  const DropdownChipOption(
    this.value,
    this.label, {
    this.description,
    this.count,
  });
  final T value;
  final String label;
  final String? description;
  final int? count;
}

/// A filter chip that shows the chosen one of a few [options] and opens a
/// menu of them (the Library's Full audio / Partial audio / All books,
/// #344). It always looks chosen: one of its options is always on.
class DropdownChip<T> extends StatelessWidget {
  const DropdownChip({
    super.key,
    required this.options,
    required this.value,
    required this.onChanged,
  });
  final List<DropdownChipOption<T>> options;
  final T value;
  final ValueChanged<T> onChanged;

  static String _text(DropdownChipOption o) =>
      o.count == null ? o.label : '${o.label}  ${o.count}';

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final current = options.firstWhere(
      (o) => o.value == value,
      orElse: () => options.first,
    );
    return MenuAnchor(
      menuChildren: [
        for (final o in options)
          MenuItemButton(
            key: Key('dropdown-chip-${o.value}'),
            leadingIcon: Icon(
              Icons.check_rounded,
              color: o.value == value ? null : Colors.transparent,
            ),
            onPressed: () => onChanged(o.value),
            child: Column(
              mainAxisSize: MainAxisSize.min,
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Text(_text(o)),
                if (o.description != null)
                  Text(
                    o.description!,
                    style: theme.textTheme.bodySmall?.copyWith(
                      color: theme.colorScheme.onSurfaceVariant,
                    ),
                  ),
              ],
            ),
          ),
      ],
      // Back closes the open menu, not the page under it.
      builder: (context, menu, _) => PopScope(
        canPop: !menu.isOpen,
        onPopInvokedWithResult: (didPop, _) {
          if (!didPop) menu.close();
        },
        child: ChoiceChip(
          selected: true,
          showCheckmark: false,
          tooltip: 'Show: ${current.label}',
          label: Row(
            mainAxisSize: MainAxisSize.min,
            children: [
              Text(_text(current)),
              const SizedBox(width: Space.s1),
              Icon(
                menu.isOpen
                    ? Icons.arrow_drop_up_rounded
                    : Icons.arrow_drop_down_rounded,
                size: 20,
              ),
            ],
          ),
          onSelected: (_) => menu.isOpen ? menu.close() : menu.open(),
        ),
      ),
    );
  }
}
