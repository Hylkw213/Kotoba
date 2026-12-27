import 'dart:async';
import 'dart:io';

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';

enum CameraFailure { denied, unavailable }

/// The camera's picture, reading QR codes from it. Android only
/// (`QrScanner.kt`); elsewhere the camera is [CameraFailure.unavailable].
class QrScanner extends StatefulWidget {
  const QrScanner({
    super.key,
    required this.onCode,
    required this.onFailing,
    required this.failure,
    this.supported,
  });

  /// Called again and again while a code is in view.
  final void Function(String text) onCode;

  /// True when there is no picture, false when it is back.
  final ValueChanged<bool> onFailing;

  /// Shown in place of the picture when there is none.
  final Widget Function(CameraFailure failure) failure;

  /// Test seam; defaults to being on Android.
  final bool? supported;

  @override
  State<QrScanner> createState() => _QrScannerState();
}

class _QrScannerState extends State<QrScanner> with WidgetsBindingObserver {
  static const _name = 'app.kotoba.companion/scanner';
  MethodChannel? _channel;
  CameraFailure? _failure;

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addObserver(this);
    if (!(widget.supported ?? Platform.isAndroid)) {
      _failure = CameraFailure.unavailable;
      WidgetsBinding.instance.addPostFrameCallback((_) {
        if (mounted) widget.onFailing(true);
      });
    }
  }

  @override
  void dispose() {
    WidgetsBinding.instance.removeObserver(this);
    _channel?.setMethodCallHandler(null);
    super.dispose();
  }

  /// Back from Android's settings with the camera allowed: carry on. Only
  /// looks, never asks: the question itself also pauses the app.
  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    if (state == AppLifecycleState.resumed &&
        _failure == CameraFailure.denied) {
      unawaited(_retryIfAllowed());
    }
  }

  Future<void> _retryIfAllowed() async {
    try {
      final ok = await const MethodChannel(_name).invokeMethod<bool>('allowed');
      if (ok != true || !mounted) return;
      setState(() => _failure = null);
      widget.onFailing(false);
    } catch (_) {}
  }

  void _fail(CameraFailure f) {
    if (!mounted) return;
    setState(() => _failure = f);
    widget.onFailing(true);
  }

  Future<void> _created(int id) async {
    final channel = _channel = MethodChannel('${_name}_$id');
    channel.setMethodCallHandler((call) async {
      if (!mounted) return;
      switch (call.method) {
        case 'code':
          widget.onCode(call.arguments as String);
        case 'failed':
          _fail(
            call.arguments == 'denied'
                ? CameraFailure.denied
                : CameraFailure.unavailable,
          );
      }
    });
    try {
      await channel.invokeMethod<void>('start');
    } catch (_) {
      _fail(CameraFailure.unavailable);
    }
  }

  @override
  Widget build(BuildContext context) {
    final f = _failure;
    if (f != null) return widget.failure(f);
    return Semantics(
      label: 'Camera',
      child: AndroidView(viewType: _name, onPlatformViewCreated: _created),
    );
  }
}
