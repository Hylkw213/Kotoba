import 'package:flutter/material.dart';
import '../theme/tokens.dart';

/// A calm, centred failure block: what happened and a way to retry.
class ErrorState extends StatelessWidget {
  const ErrorState({
    super.key,
    required this.title,
    this.message,
    this.onRetry,
    this.secondaryLabel,
    this.onSecondary,
    this.actionLabel,
    this.onAction,
    this.icon = Icons.error_outline_rounded,
    this.details,
  });
  final String title;
  final String? message;

  /// The raw error, behind a "Details" expander (for a bug report).
  final String? details;
  final VoidCallback? onRetry;
  final String? actionLabel;
  final VoidCallback? onAction;
  final String? secondaryLabel;
  final VoidCallback? onSecondary;
  final IconData icon;

  @override
  Widget build(BuildContext context) {
    final cs = Theme.of(context).colorScheme;
    final tt = Theme.of(context).textTheme;
    // Scrolls when the window is too short for it (a phone on its side).
    return Center(
      child: SingleChildScrollView(
        padding: const EdgeInsets.all(Space.s9),
        child: ConstrainedBox(
          constraints: const BoxConstraints(maxWidth: 360),
          child: Column(
            mainAxisSize: MainAxisSize.min,
            children: [
              Icon(icon, size: 32, color: cs.onSurfaceVariant),
              const SizedBox(height: Space.s7),
              Text(title, style: tt.titleMedium, textAlign: TextAlign.center),
              if (message != null) ...[
                const SizedBox(height: Space.s4),
                Text(
                  message!,
                  style: tt.bodyMedium?.copyWith(color: cs.onSurfaceVariant),
                  textAlign: TextAlign.center,
                ),
              ],
              if (details != null)
                Theme(
                  data: Theme.of(
                    context,
                  ).copyWith(dividerColor: Colors.transparent),
                  child: ExpansionTile(
                    key: const Key('error-details'),
                    dense: true,
                    title: const Text('Details', textAlign: TextAlign.center),
                    expandedAlignment: Alignment.centerLeft,
                    children: [SelectableText(details!, style: tt.bodySmall)],
                  ),
                ),
              if (onRetry != null) ...[
                const SizedBox(height: Space.s9),
                FilledButton(
                  onPressed: onRetry,
                  child: const Text('Try again'),
                ),
              ],
              if (actionLabel != null && onAction != null) ...[
                const SizedBox(height: Space.s9),
                FilledButton(onPressed: onAction, child: Text(actionLabel!)),
              ],
              if (secondaryLabel != null && onSecondary != null)
                TextButton(
                  onPressed: onSecondary,
                  child: Text(secondaryLabel!),
                ),
            ],
          ),
        ),
      ),
    );
  }
}
