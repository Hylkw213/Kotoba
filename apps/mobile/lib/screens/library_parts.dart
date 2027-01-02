import 'package:flutter/material.dart';

import '../protocol/models.dart';
import '../logic/history.dart';
import '../logic/library_view.dart';
import '../theme/tokens.dart';
import '../widgets/cover.dart';
import '../ui/ui.dart';

/// Horizontal chip row: All, the built-in smart shelves, the phone's
/// collections. Tapping the selected chip clears it.
class ShelfChips extends StatelessWidget {
  const ShelfChips({
    super.key,
    required this.docs,
    required this.collections,
    required this.value,
    required this.onChanged,
    this.onPhone = const {},
    this.queued = const {},
    this.audio,
    this.learning,
    required this.onManage,
  });

  /// How many books the Learning shelf has, when that isn't counted in
  /// [docs].
  final int? learning;

  /// In the Library: the audio filter, leading the row in place of All
  /// (the shelves filter within it).
  final Widget? audio;

  /// The smart shelves. The Library leaves out Prepared (made on the
  /// computer): what counts there is Full audio, on the phone.
  List<(String, String)> get _smart => audio == null
      ? smartShelves
      : [
          for (final s in smartShelves)
            if (s.$1 != shelfPrepared) s,
        ];
  final List<DocSummary> docs;
  final List<PhoneCollection> collections;

  /// Books in the computer's preparation queue (not Prepared yet).
  final Set<String> queued;

  /// "Manage" / "New collection".
  final VoidCallback onManage;

  /// Books that play without the computer ("On this phone" when any).
  final Set<String> onPhone;
  final String? value;
  final ValueChanged<String?> onChanged;

  @override
  Widget build(BuildContext context) {
    // Every shelf in one pass over the books (not one filter per chip).
    final counts = <String?, int>{
      null: docs.length,
      for (final c in collections)
        collectionShelf(c.id): docs
            .where((d) => c.bookIds.contains(d.id))
            .length,
    };
    final keys = [
      if (onPhone.isNotEmpty) shelfOnPhone,
      for (final (k, _) in _smart) k,
    ];
    for (final d in docs) {
      for (final k in keys) {
        if (inShelf(d, k, onPhone: onPhone, queued: queued)) {
          counts[k] = (counts[k] ?? 0) + 1;
        }
      }
    }
    if (learning case final n?) counts[shelfLearning] = n;
    Widget chip(String? key, String label) {
      final n = counts[key] ?? 0;
      return Padding(
        padding: const EdgeInsets.only(right: Space.s4),
        child: ChoiceChip(
          key: Key('shelf-${key ?? 'all'}'),
          label: Text('$label  $n'),
          selected: value == key,
          onSelected: (_) => onChanged(value == key ? null : key),
        ),
      );
    }

    return SizedBox(
      // Chips grow with the font size; so does the row. No vertical padding:
      // each chip's 48dp touch area is the row's full height.
      height: 8 + MediaQuery.textScalerOf(context).scale(40),
      child: ListView(
        key: const Key('shelf-chips'),
        scrollDirection: Axis.horizontal,
        padding: const EdgeInsets.fromLTRB(Space.s7, 0, Space.s4, 0),
        children: [
          if (audio case final a?)
            Padding(
              padding: const EdgeInsets.only(right: Space.s4),
              child: a,
            )
          else
            chip(null, 'All'),
          if (onPhone.isNotEmpty) chip(shelfOnPhone, 'On this phone'),
          // An empty smart shelf ("Prepared 0") is only noise; a
          // collection, made by hand, stays.
          for (final (key, label) in _smart)
            if ((counts[key] ?? 0) > 0 || value == key) chip(key, label),
          for (final c in collections) chip(collectionShelf(c.id), c.name),
          Padding(
            padding: const EdgeInsets.only(right: Space.s4),
            child: ActionChip(
              key: const Key('manage-collections-chip'),
              avatar: Icon(
                collections.isEmpty ? Icons.add_rounded : Icons.edit_outlined,
                size: 18,
              ),
              label: Text(collections.isEmpty ? 'New collection' : 'Manage'),
              onPressed: onManage,
            ),
          ),
        ],
      ),
    );
  }
}

/// Horizontal rail of the books you were last in; a tap resumes playback.
class ContinueRail extends StatelessWidget {
  const ContinueRail({
    super.key,
    required this.docs,
    required this.onTap,
    this.onLongPress,
  });
  final List<DocSummary> docs;
  final void Function(DocSummary) onTap;

  /// Hold a book: start selecting books, with this one selected.
  final void Function(DocSummary)? onLongPress;

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final scaler = MediaQuery.textScalerOf(context);
    final titleH =
        scaler.scale(theme.textTheme.titleSmall?.fontSize ?? 14) * 1.5;
    final captionH =
        scaler.scale(theme.textTheme.bodySmall?.fontSize ?? 12) * 1.5;
    final height = 210 + 6 + 3 + 8 + titleH * 2 + 2 + captionH + 4;
    final muted = theme.textTheme.bodySmall?.copyWith(
      color: theme.colorScheme.onSurfaceVariant,
    );
    return SizedBox(
      key: const Key('continue-rail'),
      height: height,
      child: ListView.separated(
        scrollDirection: Axis.horizontal,
        padding: const EdgeInsets.symmetric(horizontal: Space.s7),
        itemCount: docs.length,
        separatorBuilder: (_, _) => const SizedBox(width: Space.s6),
        itemBuilder: (context, i) {
          final d = docs[i];
          final fraction = isFinished(d)
              ? 1.0
              : (d.readingProgress ?? 0).clamp(0.0, 1.0);
          return SizedBox(
            width: 140,
            child: InkWell(
              key: Key('continue-${d.id}'),
              borderRadius: BorderRadius.circular(Radii.lg),
              onTap: () => onTap(d),
              onLongPress: onLongPress == null ? null : () => onLongPress!(d),
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  CoverImage(d, width: 140, height: 210, shadow: true),
                  // Under the cover, in theme colours: on the cover a light
                  // placeholder (or a pale cover) swallowed it.
                  const SizedBox(height: Space.s3),
                  ProgressLine(
                    key: Key('continue-progress-${d.id}'),
                    value: fraction,
                  ),
                  const SizedBox(height: Space.s4),
                  Text(
                    ownDirection(d.title),
                    maxLines: 2,
                    overflow: TextOverflow.ellipsis,
                    style: theme.textTheme.titleSmall,
                  ),
                  const SizedBox(height: Space.s1),
                  // How far, in words: the bar alone is a sliver early on.
                  Text(
                    progressText(d),
                    key: Key('continue-read-${d.id}'),
                    maxLines: 1,
                    overflow: TextOverflow.ellipsis,
                    style: muted,
                  ),
                ],
              ),
            ),
          );
        },
      ),
    );
  }
}
