import 'package:flutter/material.dart';

import '../logic/download_text.dart' show formatBytes, sizeText;
import '../translate/models.dart';

/// A translation model to choose: what it is like and what it costs.
class TranslationModelCard extends StatelessWidget {
  const TranslationModelCard({
    super.key,
    required this.model,
    required this.fit,
    required this.phoneMemory,
    required this.download,
    required this.onPhone,
    required this.languages,
    this.speed,
    this.enabled = true,
    this.footer,
  });
  final TranslationModel model;
  final MemoryFit fit;
  final int? phoneMemory;

  /// What has to be fetched, in words.
  final String download;

  /// What it takes up now, in bytes.
  final int onPhone;
  final String languages;

  /// Sentences a minute, once measured.
  final double? speed;
  final bool enabled;
  final Widget? footer;

  @override
  Widget build(BuildContext context) {
    final t = Theme.of(context), cs = t.colorScheme;
    final muted = t.textTheme.bodyMedium?.copyWith(color: cs.onSurfaceVariant);
    final has = phoneMemory == null
        ? ''
        : '; this phone has ${sizeText(phoneMemory!)}';
    Widget fact(String name, String value, {bool warn = false}) => Padding(
      padding: const EdgeInsets.only(top: 6),
      child: Row(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          SizedBox(width: 112, child: Text(name, style: muted)),
          Expanded(
            child: Text(
              value,
              style: t.textTheme.bodyMedium?.copyWith(
                color: warn ? cs.error : null,
              ),
            ),
          ),
        ],
      ),
    );
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        RadioListTile<TranslationModel>(
          key: Key('translation-model-${model.name}'),
          contentPadding: const EdgeInsets.symmetric(horizontal: 12),
          enabled: enabled && fit != MemoryFit.tooLittle,
          value: model,
          title: Text(model.label),
          subtitle: Text(model.summary),
        ),
        Padding(
          padding: const EdgeInsets.fromLTRB(68, 0, 24, 16),
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.stretch,
            children: [
              fact('Download', download),
              fact(
                'On this phone',
                onPhone == 0 ? 'Not downloaded' : formatBytes(onPhone),
              ),
              fact('Memory', switch (fit) {
                MemoryFit.fine =>
                  'About ${sizeText(model.memoryBytes)} while it works',
                MemoryFit.tight =>
                  'About ${sizeText(model.memoryBytes)} while it works$has, '
                      'so Android may stop it',
                MemoryFit.tooLittle =>
                  'Needs about ${sizeText(model.memoryBytes)}$has, which is '
                      'too little to run it',
              }, warn: fit != MemoryFit.fine),
              fact(
                'Speed',
                speed == null
                    ? 'Measured here when you first use it'
                    : 'About ${speed!.round()} sentences a minute on this phone',
              ),
              fact('Languages', languages),
              fact('Made by', model.license),
              ?footer,
            ],
          ),
        ),
      ],
    );
  }
}
