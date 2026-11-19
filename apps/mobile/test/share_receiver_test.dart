import 'package:flutter/services.dart';
import 'package:flutter/widgets.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:kotoba_companion/state/share_receiver.dart';

import 'state_test.dart' show uploadRig;

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();
  const channel = MethodChannel('app.kotoba.companion/share');
  final messenger =
      TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger;

  tearDown(() => messenger.setMockMethodCallHandler(channel, null));

  test(
    'no Activity (MissingPluginException) is tolerated, retried on resume',
    () async {
      final (_, um, _, _) = await uploadRig(null);
      final r = ShareReceiver(um);
      addTearDown(r.dispose);
      var accepted = -1, rejected = -1;
      r.onShared = (a, b) {
        accepted = a;
        rejected = b;
      };
      // No handler registered: invokeMethod throws MissingPluginException.
      await r.start();
      expect(accepted, -1);

      // The Activity appears with a share intent waiting.
      messenger.setMockMethodCallHandler(channel, (call) async {
        expect(call.method, 'ready');
        return [
          {'path': '/nonexistent/x.txt', 'name': 'x.txt', 'mime': 'text/plain'},
        ];
      });
      WidgetsBinding.instance.handleAppLifecycleStateChanged(
        AppLifecycleState.resumed,
      );
      await Future<void>.delayed(const Duration(milliseconds: 50));
      expect(rejected, 1);
      expect(accepted, 0);
    },
  );
}
