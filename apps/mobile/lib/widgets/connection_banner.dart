import 'package:flutter/material.dart';

import '../app.dart';
import '../state/app_state.dart';

/// Connecting to the desktop / looking for it (+ retry). Hidden while
/// connected (see [ConnectionDot]).
class ConnectionBanner extends StatelessWidget {
  const ConnectionBanner({super.key});

  @override
  Widget build(BuildContext context) {
    final app = Deps.of(context).app;
    return ListenableBuilder(
      listenable: app,
      builder: (context, _) {
        final cs = Theme.of(context).colorScheme;
        late final String text;
        late final Color bg, fg;
        late final Widget trailing;
        switch (app.status) {
          case ConnStatus.connecting:
            text = 'Connecting to ${app.desktop?.name ?? 'desktop'}…';
            bg = cs.surfaceContainerHighest;
            fg = cs.onSurfaceVariant;
            trailing = const SizedBox(
              width: 16,
              height: 16,
              child: CircularProgressIndicator(strokeWidth: 2),
            );
          case ConnStatus.connected:
            // Quiet once connected: the app bars show a small status dot.
            return const SizedBox.shrink();
          case ConnStatus.searching:
            text =
                app.listenError ??
                'Looking for ${app.desktop?.name ?? 'your desktop'} — make sure Kotoba is open on your computer and you\'re on the same Wi-Fi';
            bg = cs.errorContainer;
            fg = cs.onErrorContainer;
            trailing = TextButton(
              onPressed: app.reconnect,
              child: Text('Retry', style: TextStyle(color: fg)),
            );
          case ConnStatus.revoked:
            text = 'This phone was removed on your computer — pair again';
            bg = cs.errorContainer;
            fg = cs.onErrorContainer;
            trailing = TextButton(
              onPressed: app.forget, // back to the pairing screen
              child: Text('Pair', style: TextStyle(color: fg)),
            );
          case ConnStatus.unpaired:
            return const SizedBox.shrink();
        }
        return Material(
          color: bg,
          child: Padding(
            padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 8),
            child: Row(
              children: [
                Expanded(
                  child: Text(text, style: TextStyle(color: fg)),
                ),
                trailing,
              ],
            ),
          ),
        );
      },
    );
  }
}

/// Small "connected" status for an app bar: a dot and the desktop's name.
/// Empty unless connected (the banner covers every other state).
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
