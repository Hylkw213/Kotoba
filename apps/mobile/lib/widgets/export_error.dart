import 'package:flutter/material.dart';

import '../protocol/friendly_error.dart';

/// Friendly failure text with the raw message behind a "Details" expander.
class FailedExport extends StatelessWidget {
  const FailedExport(this.error, {super.key});
  final FriendlyError error;

  @override
  Widget build(BuildContext context) {
    final cs = Theme.of(context).colorScheme;
    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        Text(
          error.summary,
          key: const Key('export-error-summary'),
          style: TextStyle(color: cs.error),
        ),
        if (error.details != null)
          Theme(
            data: Theme.of(context).copyWith(dividerColor: Colors.transparent),
            child: ExpansionTile(
              key: const Key('export-error-details'),
              tilePadding: EdgeInsets.zero,
              dense: true,
              title: const Text('Details'),
              expandedAlignment: Alignment.centerLeft,
              children: [
                SelectableText(
                  error.details!,
                  style: Theme.of(context).textTheme.bodySmall,
                ),
              ],
            ),
          ),
      ],
    );
  }
}
