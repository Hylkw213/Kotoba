import 'package:flutter/material.dart';

import '../app.dart';
import '../state/app_state.dart';

/// Only shown when this phone was removed on the desktop (revoked): the one
/// state that needs action, with a button back to pairing. Connecting and
/// searching are silent (Settings shows the connection status); see also
/// [ConnectionDot].
class ConnectionBanner extends StatelessWidget {
  const ConnectionBanner({super.key});

  @override
  Widget build(BuildContext context) {
    final app = Deps.of(context).app;
    return ListenableBuilder(
      listenable: app,
      builder: (context, _) {
        if (app.status != ConnStatus.revoked) return const SizedBox.shrink();
        final cs = Theme.of(context).colorScheme;
        final fg = cs.onErrorContainer;
        return Material(
          color: cs.errorContainer,
          child: Padding(
            padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 8),
            child: Row(
              children: [
                Expanded(
                  child: Text(
                    'This phone was removed on your computer — pair again',
                    style: TextStyle(color: fg),
                  ),
                ),
                TextButton(
                  onPressed: app.forget, // back to the pairing screen
                  child: Text('Pair', style: TextStyle(color: fg)),
                ),
              ],
            ),
          ),
        );
      },
    );
  }
}

/// Small "connected" status for an app bar: a dot and the desktop's name.
/// Empty unless connected (Settings shows every other state).
class ConnectionDot extends StatelessWidget {
  const ConnectionDot({super.key});

  @override
  Widget build(BuildContext context) {
    final app = Deps.of(context).app;
    return ListenableBuilder(
      listenable: app,
      builder: (context, _) {
        if (app.status != ConnStatus.connected) return const SizedBox.shrink();
        final theme = Theme.of(context);
        final name = app.desktop?.name ?? 'desktop';
        return Semantics(
          label: 'Connected to $name',
          child: Padding(
            key: const Key('connection-dot'),
            padding: const EdgeInsets.only(left: 8, right: 16),
            child: ConstrainedBox(
              constraints: const BoxConstraints(maxWidth: 120),
              child: Row(
                mainAxisSize: MainAxisSize.min,
                children: [
                  Container(
                    width: 8,
                    height: 8,
                    decoration: BoxDecoration(
                      color: theme.colorScheme.primary,
                      shape: BoxShape.circle,
                    ),
                  ),
                  const SizedBox(width: 6),
                  Flexible(
                    child: Text(
                      name,
                      maxLines: 1,
                      overflow: TextOverflow.ellipsis,
                      style: theme.textTheme.labelMedium?.copyWith(
                        color: theme.colorScheme.onSurfaceVariant,
                      ),
                    ),
                  ),
                ],
              ),
            ),
          ),
        );
      },
    );
  }
}
