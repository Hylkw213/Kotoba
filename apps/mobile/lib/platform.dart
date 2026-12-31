import 'dart:async';

import 'package:flutter/services.dart';
import 'package:flutter/widgets.dart' hide KeepAlive;
import 'package:flutter_foreground_task/flutter_foreground_task.dart';

const _channel = MethodChannel('app.kotoba.companion/platform');

/// Human name for this phone, shown on the desktop's device list.
Future<String> deviceName() async {
  try {
    final n = await _channel.invokeMethod<String>('deviceName');
    if (n != null && n.isNotEmpty) return n;
  } catch (_) {}
  return 'Android phone';
}

/// Has the media keys PLAY and PAUSE only play and only pause, instead of
/// toggling (#192). Once the media session is up; false where that isn't
/// possible (not Android, or no Activity yet).
Future<bool> separateMediaKeys() async {
  try {
    return await _channel.invokeMethod<bool>('separateMediaKeys') ?? false;
  } catch (_) {
    return false;
  }
}

/// Keeps the screen from turning off while [on] (Android; nothing elsewhere).
/// Only for this app's window: leaving the app lets it sleep as usual.
Future<void> keepScreenOn(bool on) async {
  try {
    await _channel.invokeMethod('keepScreenOn', {'on': on});
  } catch (_) {
    // Not Android (Linux dev build, tests): the screen does what it does.
  }
}

/// Whether the Play Store installed the app; null when Android can't be asked
/// (not Android, or started by a headset button without an Activity).
Future<bool?> installedFromPlay() async {
  try {
    return await _channel.invokeMethod<bool>('fromPlayStore');
  } catch (_) {
    return null;
  }
}

/// Opens [url] in the browser; false when that didn't work.
Future<bool> openInBrowser(String url) async {
  try {
    return await _channel.invokeMethod<bool>('openUrl', {'url': url}) ?? false;
  } catch (_) {
    return false;
  }
}

/// Opens Android's installer with the update at [path] (in the cache folder's
/// `kotoba_update/`); false when that didn't work. Android asks the user, the
/// first time also whether Kotoba may install apps.
Future<bool> installApk(String path) async {
  try {
    return await _channel.invokeMethod<bool>('installApk', {'path': path}) ??
        false;
  } catch (_) {
    return false;
  }
}

/// Tells Android the app's own light or dark mode ('system', 'light' or
/// 'dark'), so the window it shows while the app starts matches too.
Future<void> setAppNightMode(String mode) async {
  try {
    await _channel.invokeMethod('nightMode', {'mode': mode});
  } catch (_) {
    // Not Android (Linux dev build, tests).
  }
}

/// Posts a plain "something arrived" notification (Android). A no-op in tests.
abstract class Notifier {
  Future<void> show(String title, String body);
}

class NoopNotifier implements Notifier {
  @override
  Future<void> show(String title, String body) async {}
}

class PlatformNotifier implements Notifier {
  @override
  Future<void> show(String title, String body) async {
    try {
      await _channel.invokeMethod('notify', {'title': title, 'body': body});
    } catch (_) {}
  }
}

/// Whether Android lets the app keep working with the screen off (exempt from
/// battery optimization, "Unrestricted" on Samsung). Without it, Android may
/// stop a download shortly after the screen turns off.
abstract class BackgroundAllowance {
  /// True when allowed, or when unknown / not applicable (tests, non-Android).
  Future<bool> isAllowed();

  /// Opens Android's page about the app, where Battery > Unrestricted allows
  /// it; true when it was opened.
  Future<bool> request();
}

class NoopBackgroundAllowance implements BackgroundAllowance {
  @override
  Future<bool> isAllowed() async => true;
  @override
  Future<bool> request() async => false;
}

class PlatformBackgroundAllowance implements BackgroundAllowance {
  @override
  Future<bool> isAllowed() async {
    try {
      return await _channel.invokeMethod<bool>(
            'isIgnoringBatteryOptimizations',
          ) ??
          true;
    } on MissingPluginException {
      return true;
    } catch (_) {
      return true;
    }
  }

  @override
  Future<bool> request() async {
    try {
      return await _channel.invokeMethod<bool>('openAppSettings') ?? false;
    } catch (_) {
      return false;
    }
  }
}

/// Keeps the process alive during transfers (foreground service + progress
/// notification). A no-op implementation is used in tests.
abstract class KeepAlive {
  Future<void> begin(String text);
  Future<void> update(String text);
  Future<void> end();
}

class NoopKeepAlive implements KeepAlive {
  @override
  Future<void> begin(String text) async {}
  @override
  Future<void> update(String text) async {}
  @override
  Future<void> end() async {}
}

/// Ref-counted: uploads and downloads share one service; it stops when the
/// last user calls [end].
class ForegroundKeepAlive implements KeepAlive {
  static bool _inited = false;
  static int _users = 0;

  /// Current begin/end balance (for tests).
  static int get users => _users;
  static void init() {
    if (_inited) return;
    _inited = true;
    FlutterForegroundTask.init(
      androidNotificationOptions: AndroidNotificationOptions(
        channelId: 'kotoba_transfers',
        channelName: 'Transfers',
        channelDescription: 'Shown while Kotoba downloads or uploads books.',
        onlyAlertOnce: true,
      ),
      iosNotificationOptions: const IOSNotificationOptions(),
      foregroundTaskOptions: ForegroundTaskOptions(
        eventAction: ForegroundTaskEventAction.nothing(),
        allowWakeLock: true,
        allowWifiLock: true,
      ),
    );
  }

  /// The service is started, changed and stopped one after the other: a
  /// transfer can be over while Android still asks about notifications.
  static Future<void> _last = Future.value();
  static Future<void> _next(Future<void> Function() f) =>
      _last = _last.then((_) => f()).catchError((Object _) {
        // Transfers still work while the app is in the foreground.
      });

  static const _icon = NotificationIcon(
    metaDataName: 'app.kotoba.companion.notification_icon',
  );

  @override
  Future<void> begin(String text) {
    _users++;
    return _next(() async {
      init();
      // Ask only when it is missing and the app is on screen: asking from
      // the background pops the permission activity over whatever the user
      // is doing.
      final state = WidgetsBinding.instance.lifecycleState;
      if (_users > 0 &&
          (state == null || state == AppLifecycleState.resumed) &&
          await FlutterForegroundTask.checkNotificationPermission() !=
              NotificationPermission.granted) {
        // Not for ever: the next transfers wait for this one.
        await FlutterForegroundTask.requestNotificationPermission().timeout(
          const Duration(minutes: 1),
          onTimeout: () => NotificationPermission.denied,
        );
      }
      if (_users == 0) return; // over meanwhile
      if (await FlutterForegroundTask.isRunningService) {
        await FlutterForegroundTask.updateService(
          notificationTitle: 'Kotoba',
          notificationText: text,
        );
      } else {
        await FlutterForegroundTask.startService(
          serviceTypes: [ForegroundServiceTypes.dataSync],
          notificationTitle: 'Kotoba',
          notificationText: text,
          notificationIcon: _icon,
        );
      }
    });
  }

  @override
  Future<void> update(String text) => _next(() async {
    if (_users > 0 && await FlutterForegroundTask.isRunningService) {
      await FlutterForegroundTask.updateService(
        notificationTitle: 'Kotoba',
        notificationText: text,
      );
    }
  });

  @override
  Future<void> end() {
    if (_users > 0) _users--;
    return _next(() async {
      if (_users == 0 && await FlutterForegroundTask.isRunningService) {
        await FlutterForegroundTask.stopService();
      }
    });
  }
}

/// Wraps a [KeepAlive] and also holds the app's listener open
/// (`AppState.holdListening`) for as long as a transfer is running, so the
/// desktop can keep dialing in while the app is in the background.
class HoldingKeepAlive implements KeepAlive {
  HoldingKeepAlive(this.inner, this.hold);
  final KeepAlive inner;
  final void Function() Function() hold;
  final List<void Function()> _releases = [];

  @override
  Future<void> begin(String text) {
    _releases.add(hold());
    return inner.begin(text);
  }

  @override
  Future<void> update(String text) => inner.update(text);

  @override
  Future<void> end() {
    if (_releases.isNotEmpty) _releases.removeLast()();
    return inner.end();
  }
}

/// Whether the phone currently has a network that can reach a computer on
/// the LAN (Wi-Fi / Ethernet / VPN). Android tells us the moment it changes,
/// far sooner than a dead TCP socket does.
abstract class NetworkWatcher {
  /// Current state (true when unknown).
  Future<bool> current();

  /// Emits on every change.
  Stream<bool> get changes;
}

class PlatformNetworkWatcher implements NetworkWatcher {
  PlatformNetworkWatcher() {
    _channel.setMethodCallHandler((call) async {
      if (call.method == 'onNetwork' && call.arguments is bool) {
        _changes.add(call.arguments as bool);
      }
    });
  }
  static const _channel = MethodChannel('app.kotoba.companion/network');
  final _changes = StreamController<bool>.broadcast();

  @override
  Stream<bool> get changes => _changes.stream;

  @override
  Future<bool> current() async {
    try {
      return await _channel.invokeMethod<bool>('current') ?? true;
    } catch (_) {
      return true;
    }
  }
}
