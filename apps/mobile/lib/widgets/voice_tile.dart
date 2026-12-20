import 'dart:async';
import 'dart:io';

import 'package:flutter/material.dart';

import '../app.dart';
import '../player/voice_sample_player.dart';

/// One voice in a pick-one list: a play button for its sample, its name, and
/// optionally a star.
class VoiceTile extends StatelessWidget {
  const VoiceTile({
    super.key,
    required this.id,
    required this.name,
    required this.samples,
    required this.selected,
    required this.onSelect,
    this.sampleKey = '',
    this.sample,
    this.subtitle,
    this.favourite,
    this.onFavourite,
  });

  /// Names the play button and star in tests.
  final String id;
  final String name;
  final String? subtitle;
  final VoiceSamplePlayer samples;
  final String sampleKey;

  /// Gets the sample; null when it can't be played now (no play button).
  final Future<File> Function()? sample;
  final bool selected;
  final VoidCallback? onSelect;

  /// Null: no star.
  final bool? favourite;
  final VoidCallback? onFavourite;

  @override
  Widget build(BuildContext context) {
    final star = favourite;
    return ListenableBuilder(
      listenable: samples,
      builder: (context, _) {
        final on = sample != null && samples.playing == sampleKey;
        final note = sample != null && samples.failed == sampleKey
            ? "Couldn't play this voice"
            : subtitle;
        return ListTile(
          contentPadding: const EdgeInsets.only(left: 12, right: 24),
          selected: selected,
          leading: sample == null
              ? const SizedBox(width: 48)
              : IconButton(
                  key: Key('$id-play'),
                  tooltip: '${on ? 'Stop' : 'Play'} $name',
                  icon: on && samples.loading
                      ? const SizedBox.square(
                          dimension: 20,
                          child: CircularProgressIndicator(strokeWidth: 2),
                        )
                      : Icon(
                          on ? Icons.stop_rounded : Icons.play_arrow_rounded,
                        ),
                  onPressed: () {
                    // The book that is playing stops while a sample speaks.
                    final book = Deps.maybeOf(context)?.player?.current;
                    if (book != null && book.playing) unawaited(book.pause());
                    unawaited(samples.toggle(sampleKey, sample!));
                  },
                ),
          title: Text(name),
          subtitle: note == null ? null : Text(note),
          trailing: Row(
            mainAxisSize: MainAxisSize.min,
            children: [
              if (star != null)
                IconButton(
                  key: Key('$id-star'),
                  tooltip: star
                      ? 'Remove from favourites'
                      : 'Add to favourites',
                  isSelected: star,
                  icon: const Icon(Icons.star_outline_rounded),
                  selectedIcon: const Icon(Icons.star_rounded),
                  onPressed: onFavourite,
                ),
              Icon(
                selected
                    ? Icons.radio_button_checked_rounded
                    : Icons.radio_button_unchecked_rounded,
              ),
            ],
          ),
          onTap: onSelect,
        );
      },
    );
  }
}
