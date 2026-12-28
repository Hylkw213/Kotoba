import 'package:flutter/material.dart';

import '../theme/tokens.dart';
import '../ui/ui.dart';

/// The scrolling column of a settings page: at most 600 wide, centred.
class SettingsColumn extends StatelessWidget {
  const SettingsColumn({super.key, required this.children});
  final List<Widget> children;

  @override
  Widget build(BuildContext context) {
    final spare = (MediaQuery.sizeOf(context).width - 600) / 2;
    final side = Space.s7 + (spare > 0 ? spare : 0);
    return ListView(
      padding: EdgeInsets.fromLTRB(side, Space.s4, side, Space.s10),
      children: children,
    );
  }
}

/// Runs a settings change, with a snackbar if it could not even be saved
/// on the phone.
Future<void> saveSetting(
  BuildContext context,
  Future<void> Function() f,
) async {
  try {
    await f();
  } catch (_) {
    if (context.mounted) {
      ScaffoldMessenger.maybeOf(
        context,
      )?.showSnackBar(messageSnackBar("Couldn't save this setting"));
    }
  }
}
