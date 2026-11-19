import 'dart:io';

import 'package:flutter/services.dart';
import 'package:flutter/widgets.dart';

import 'upload_manager.dart';

/// Feeds files shared into the app (Android share sheet) to the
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
  void Function(int accepted, int rejected)? onShared;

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
    var ok = 0, bad = 0;
    for (final f in files) {
      final m = Map<String, dynamic>.from(f as Map);
      final accepted = await uploads.enqueue(
        m['path'] as String,
        name: m['name'] as String?,
        mime: m['mime'] as String?,
      );
      accepted ? ok++ : bad++;
      try {
        await File(
          m['path'] as String,
        ).delete(); // cache copy; outbox has its own
      } catch (_) {}
    }
    onShared?.call(ok, bad);
  }
}
