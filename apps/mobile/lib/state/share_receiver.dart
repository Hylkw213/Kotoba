import 'dart:io';

import 'package:flutter/services.dart';
import 'package:flutter/widgets.dart';

import '../logic/labels.dart';
import 'add_books.dart';
import 'local_books.dart';
import 'upload_manager.dart';

/// Feeds files that come from other apps ("Open with", the share sheet) to the
/// [UploadManager]. MainActivity.kt copies each shared content URI into its
/// incoming dir and hands us `{path, name, mime}`; we then add it (addBooks)
/// and delete that copy. A copy left by an app killed before that comes again
/// with "ready" at the next start (#190).
///
/// (A small MethodChannel instead of `receive_sharing_intent`: that plugin
/// now requires compileSdk 37 and only offers image/video/text-centric
/// handling; the channel is ~60 lines and has no such coupling.)
class ShareReceiver with WidgetsBindingObserver {
  ShareReceiver(this.uploads, {this.local});
  final UploadManager uploads;

  /// Takes EPUBs while there is no computer.
  final LocalBooks? local;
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
    final added = <BookFile>[];
    final problems = <String>[];
    final metas = <String>[]; // MainActivity's note of a file's type
    for (final f in files) {
      final m = Map<String, dynamic>.from(f as Map);
      final path = m['path'] as String?;
      final name = m['name'] as String?;
      if (path == null) {
        // MainActivity couldn't take it; it says why.
        problems.add(switch (m['error']) {
          'text' => "That's text or a link, not a file. Share the file itself.",
          'size' => '${name == null ? 'This file' : quoted(name)} is too big.',
          _ => "Couldn't open ${name == null ? 'this file' : quoted(name)}.",
        });
        continue;
      }
      added.add((path: path, name: name, mime: m['mime'] as String?));
      if (m['meta'] case final String meta) metas.add(meta);
    }
    final text = await addBooks(
      uploads,
      local,
      added,
      opened: true,
      problems: problems,
    );
    // The received copies (the app has its own now), and their types.
    for (final path in [...added.map((f) => f.path), ...metas]) {
      try {
        await File(path).delete();
      } catch (_) {}
    }
    if (text != null) onMessage?.call(text);
  }
}
