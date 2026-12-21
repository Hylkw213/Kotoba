import 'dart:io';

import 'package:flutter/services.dart';
import 'package:flutter/widgets.dart';

import 'upload_manager.dart';

/// Feeds files that come from other apps ("Open with", the share sheet) to the
/// [UploadManager]. MainActivity.kt copies each shared content URI into the
/// cache dir and hands us `{path, name, mime}`; we then copy it into the
/// persistent outbox (UploadManager.enqueue) and upload or queue it.
///
/// (A small MethodChannel instead of `receive_sharing_intent`: that plugin
/// now requires compileSdk 37 and only offers image/video/text-centric
/// handling; the channel is ~60 lines and has no such coupling.)
class ShareReceiver with WidgetsBindingObserver {
  ShareReceiver(this.uploads);
  final UploadManager uploads;
  static const _channel = MethodChannel('app.kotoba.companion/share');

  /// Says what happened to the files (a snackbar).
  void Function(String text)? onMessage;

  bool _ready = false;
  bool _observing = false;

  /// Asks MainActivity for a share that started the app and starts listening
  /// for later ones. The channel only exists while MainActivity is up: a cold
  /// start by a media button runs Dart with no Activity, and `ready` then
  /// throws MissingPluginException. That is not an error: we try again each
  /// time the app comes to the foreground (the Activity exists by then).
  Future<void> start() async {
    if (!_observing) {
      _observing = true;
      WidgetsBinding.instance.addObserver(this);
    }
    if (_ready) return;
    _channel.setMethodCallHandler((call) async {
      if (call.method == 'onShared') await _handle(call.arguments as List);
    });
    try {
      final initial = await _channel.invokeMethod<List>('ready');
      _ready = true;
      if (initial != null) await _handle(initial);
    } on MissingPluginException {
      // No Activity yet; retried on resume.
    }
  }

  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    if (state == AppLifecycleState.resumed && !_ready) start();
  }

  void dispose() {
    if (_observing) WidgetsBinding.instance.removeObserver(this);
    _observing = false;
  }

  Future<void> _handle(List files) async {
    final added = <String>[];
    final problems = <String>[];
    for (final f in files) {
      final m = Map<String, dynamic>.from(f as Map);
      final path = m['path'] as String?;
      final name = m['name'] as String?;
      if (path == null) {
        // MainActivity couldn't take it; it says why.
        problems.add(switch (m['error']) {
          'text' => "That's text or a link, not a file. Share the file itself.",
          'size' => '“$name” is too big.',
          _ => "Couldn't open ${name == null ? 'this file' : '“$name”'}.",
        });
        continue;
      }
      final problem = await uploads.enqueue(
        path,
        name: name,
        mime: m['mime'] as String?,
        opened: true,
      );
      problem == null ? added.add(name ?? path) : problems.add(problem);
      try {
        await File(path).delete(); // cache copy; outbox has its own
      } catch (_) {}
    }
    final text = describeAdded(uploads, added, problems);
    if (text != null) onMessage?.call(text);
  }
}

/// What to tell the user after choosing, opening or sharing files; null when
/// there was nothing.
String? describeAdded(
  UploadManager uploads,
  List<String> added,
  List<String> problems,
) {
  final parts = [
    if (added.isNotEmpty) uploads.addedMessage(added),
    if (!uploads.app.isConnected &&
        added.any((n) => bookFormat(n) == BookFormat.epub))
      'You can read ${added.length == 1 ? 'it' : 'EPUBs'} on this phone now: '
          'see Library.',
    if (problems.length == 1) problems.single,
    if (problems.length > 1)
      "${problems.length} files can't be added. ${problems.first}",
  ];
  return parts.isEmpty ? null : parts.join(' ');
}
