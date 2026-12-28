import 'dart:async';

import 'package:flutter/material.dart';

import '../deps.dart';
import '../app_info.dart';
import '../platform.dart';
import '../state/update_checker.dart';
import '../ui/ui.dart';
import '../widgets/settings_page.dart';

/// Settings > About: the version, updates and the privacy policy.
class AboutScreen extends StatelessWidget {
  const AboutScreen({super.key});

  @override
  Widget build(BuildContext context) => Scaffold(
    appBar: AppBar(title: const Text('About')),
    body: SettingsColumn(
      children: [
        GroupCard(
          children: [
            // The update check says which version this is.
            if (Deps.of(context).updates case final updates?)
              UpdatesTiles(updates: updates)
            else
              const ListTile(
                key: Key('app-version'),
                title: Text('Kotoba for Android'),
                subtitle: Text('Version $appVersion'),
              ),
            ListTile(
              key: const Key('privacy-note'),
              title: const Text('Privacy policy'),
              trailing: const Icon(Icons.open_in_new_rounded),
              onTap: () => unawaited(_openPrivacyPolicy(context)),
            ),
          ],
        ),
      ],
    ),
  );

  Future<void> _openPrivacyPolicy(BuildContext context) async {
    if (await openInBrowser(privacyPolicyUrl) || !context.mounted) return;
    ScaffoldMessenger.maybeOf(context)?.showSnackBar(
      messageSnackBar("Couldn't open the browser. Go to $privacyPolicyUrl"),
    );
  }
}

/// "Check for updates" and "Check once a week", worded as on the desktop
/// (UpdatesSetting.tsx). Only these two use the internet.
class UpdatesTiles extends StatefulWidget {
  const UpdatesTiles({super.key, required this.updates, this.open});
  final UpdateChecker updates;

  /// Test seam; defaults to [openInBrowser].
  final Future<bool> Function(String url)? open;

  @override
  State<UpdatesTiles> createState() => _UpdatesTilesState();
}

class _UpdatesTilesState extends State<UpdatesTiles> {
  String? _error;

  Future<void> _check() async {
    setState(() => _error = null);
    try {
      await widget.updates.check();
    } on UpdateCheckFailed catch (e) {
      if (mounted) setState(() => _error = e.message);
    }
  }

  Future<void> _open(String url) async {
    if (await (widget.open ?? openInBrowser)(url) || !mounted) return;
    ScaffoldMessenger.maybeOf(
      context,
    )?.showSnackBar(messageSnackBar("Couldn't open the browser. Go to $url"));
  }

  String _status(BuildContext context) {
    final u = widget.updates;
    final have = 'You have Kotoba ${u.currentVersion}.';
    final at = u.checkedAt;
    if (at == null || u.available != null) return have;
    final day = MaterialLocalizations.of(context).formatShortDate(at);
    return '$have No newer version on $day.';
  }

  @override
  Widget build(BuildContext context) {
    final u = widget.updates;
    return ListenableBuilder(
      listenable: u,
      builder: (context, _) {
        final available = u.available;
        return Column(
          children: [
            if (available != null)
              ListTile(
                key: const Key('update-available'),
                title: Text('Kotoba $available is available'),
                subtitle: const Text('From GitHub; update your computer too'),
                trailing: const Icon(Icons.open_in_new_rounded),
                onTap: () => _open(UpdateChecker.releaseUrl(available)),
              ),
            ListTile(
              key: const Key('update-check'),
              title: const Text('Check for updates'),
              subtitle: Text(
                u.checking ? 'Checking…' : _error ?? _status(context),
                key: const Key('update-status'),
              ),
              onTap: u.checking ? null : _check,
            ),
            SwitchListTile(
              key: const Key('update-weekly'),
              title: const Text('Check once a week'),
              subtitle: const Text(
                'Asks GitHub; a new version puts a dot on Settings',
              ),
              value: u.weekly,
              onChanged: (v) => saveSetting(context, () => u.setWeekly(v)),
            ),
          ],
        );
      },
    );
  }
}
