import 'package:flutter/material.dart';

import '../deps.dart';
import '../theme/tokens.dart';
import '../state/app_state.dart';
import '../ui/ui.dart';

/// Only shown when this phone was removed on the desktop (revoked): the one
/// state that needs action, with a button back to pairing. Connecting and
/// searching are silent (Settings shows the connection status); see also
/// [ConnectionDot].
class ConnectionBanner extends StatelessWidget {
  const ConnectionBanner({super.key, required this.onPair});

  /// Pairs again, once the old computer is forgotten.
  final Future<void> Function(NavigatorState nav) onPair;

  @override
  Widget build(BuildContext context) {
    final app = Deps.of(context).app;
    return ListenableBuilder(
      listenable: app,
      builder: (context, _) {
        if (app.status != ConnStatus.revoked) return const SizedBox.shrink();
        return NoticeBanner(
          message: 'This phone was removed on your computer — pair again',
          isError: true,
          edgeToEdge: true,
          actionLabel: 'Pair',
          onAction: () async {
            final nav = Navigator.of(context);
            await app.forget();
            await onPair(nav);
          },
        );
      },
    );
  }
}

/// A quiet line at the top of the Library while the computer is out of
/// reach: what is shown, and that it is fine.
class OfflineStrip extends StatelessWidget {
  const OfflineStrip({
    super.key,
    this.text = 'Offline · showing books on this phone',
  });
  final String text;

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final muted = theme.colorScheme.onSurfaceVariant;
    return Semantics(
      liveRegion: true,
      child: Padding(
        key: const Key('offline-strip'),
        padding: const EdgeInsets.fromLTRB(
          Space.s7,
          Space.s2,
          Space.s7,
          Space.s2,
        ),
        child: Row(
          children: [
            Icon(Icons.cloud_off_rounded, size: 16, color: muted),
            const SizedBox(width: Space.s4),
            Expanded(
              child: Text(
                text,
                style: theme.textTheme.bodySmall?.copyWith(color: muted),
              ),
            ),
          ],
        ),
      ),
    );
  }
}

/// Small "connected" status for an app bar: a dot and the desktop's name.
/// Empty unless connected (Settings shows every other state). As the way
/// to the computer's books ([onTap]) it stays while paired: out of reach,
/// the dot is hollow and the page says so (#344).
class ConnectionDot extends StatelessWidget {
  const ConnectionDot({super.key, this.showName = true, this.onTap});

  /// False on narrow screens: the dot alone (the name is still spoken).
  final bool showName;

  /// Opens the computer's books (the Library, #344): the name gets a
  /// chevron and is a button.
  final VoidCallback? onTap;

  @override
  Widget build(BuildContext context) {
    final app = Deps.of(context).app;
    return ListenableBuilder(
      listenable: app,
      builder: (context, _) {
        final tap = onTap;
        final on = app.status == ConnStatus.connected;
        final paired = app.isPaired && app.status != ConnStatus.revoked;
        if (!on && (tap == null || !paired)) return const SizedBox.shrink();
        final theme = Theme.of(context);
        final name = app.desktop?.name ?? 'desktop';
        final dot = Padding(
          key: const Key('connection-dot'),
          padding: tap == null
              ? const EdgeInsets.only(left: Space.s4, right: Space.s7)
              : const EdgeInsets.fromLTRB(
                  Space.s4,
                  Space.s6,
                  Space.s2,
                  Space.s6,
                ),
          child: ConstrainedBox(
            constraints: BoxConstraints(maxWidth: tap == null ? 120 : 144),
            child: Row(
              mainAxisSize: MainAxisSize.min,
              children: [
                Container(
                  width: 8,
                  height: 8,
                  decoration: BoxDecoration(
                    color: on ? theme.colorScheme.primary : null,
                    border: on
                        ? null
                        : Border.all(
                            color: theme.colorScheme.onSurfaceVariant,
                            width: 1.5,
                          ),
                    shape: BoxShape.circle,
                  ),
                ),
                if (showName) ...[
                  const SizedBox(width: Space.s3),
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
                if (tap != null)
                  Icon(
                    Icons.expand_more_rounded,
                    size: 20,
                    color: theme.colorScheme.onSurfaceVariant,
                  ),
              ],
            ),
          ),
        );
        if (tap == null) {
          return Semantics(label: 'Connected to $name', child: dot);
        }
        return Padding(
          padding: const EdgeInsets.only(right: Space.s4),
          child: Semantics(
            button: true,
            label:
                "${on ? 'Connected to' : 'Not connected to'} $name. "
                "Show the computer's books",
            excludeSemantics: true,
            child: InkWell(
              key: const Key('computer-books'),
              borderRadius: BorderRadius.circular(Radii.full),
              onTap: tap,
              child: dot,
            ),
          ),
        );
      },
    );
  }
}
