import 'package:flutter/material.dart';

/// Asks for one line of text (a new name). Returns the trimmed text, or
/// null when cancelled; the action stays off while the field is empty.
Future<String?> showTextInputDialog(
  BuildContext context, {
  required String title,
  required String label,
  required String confirmLabel,
  String initial = '',
  Key? fieldKey,
}) => showDialog<String>(
  context: context,
  builder: (_) => _TextInputDialog(
    title: title,
    label: label,
    confirmLabel: confirmLabel,
    initial: initial,
    fieldKey: fieldKey,
  ),
);

class _TextInputDialog extends StatefulWidget {
  const _TextInputDialog({
    required this.title,
    required this.label,
    required this.confirmLabel,
    required this.initial,
    this.fieldKey,
  });
  final String title, label, confirmLabel, initial;
  final Key? fieldKey;
  @override
  State<_TextInputDialog> createState() => _TextInputDialogState();
}

class _TextInputDialogState extends State<_TextInputDialog> {
  late final _ctl = TextEditingController(text: widget.initial);

  @override
  void dispose() {
    _ctl.dispose();
    super.dispose();
  }

  void _done() {
    final v = _ctl.text.trim();
    if (v.isNotEmpty) Navigator.pop(context, v);
  }

  @override
  Widget build(BuildContext context) => AlertDialog(
    title: Text(widget.title),
    content: TextField(
      key: widget.fieldKey,
      controller: _ctl,
      autofocus: true,
      decoration: InputDecoration(labelText: widget.label),
      textCapitalization: TextCapitalization.sentences,
      onChanged: (_) => setState(() {}),
      onSubmitted: (_) => _done(),
    ),
    actions: [
      TextButton(
        onPressed: () => Navigator.pop(context),
        child: const Text('Cancel'),
      ),
      FilledButton(
        onPressed: _ctl.text.trim().isEmpty ? null : _done,
        child: Text(widget.confirmLabel),
      ),
    ],
  );
}
