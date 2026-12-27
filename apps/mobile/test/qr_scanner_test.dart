import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:kotoba_companion/widgets/qr_scanner.dart';

const _name = 'app.kotoba.companion/scanner';

void main() {
  testWidgets('no camera outside Android: the failure is shown', (t) async {
    var failed = 0;
    await t.pumpWidget(
      MaterialApp(
        home: QrScanner(
          onCode: (_) {},
          onFailing: (f) => failed += f ? 1 : 0,
          failure: (f) => Text('$f'),
        ),
      ),
    );
    await t.pump();
    expect(find.text('${CameraFailure.unavailable}'), findsOneWidget);
    expect(failed, 1);
  });

  testWidgets('passes codes on; allowed in the settings after all', (t) async {
    final m = t.binding.defaultBinaryMessenger;
    int? id;
    var starts = 0;
    var allowed = false;
    m.setMockMethodCallHandler(SystemChannels.platform_views, (c) async {
      if (c.method != 'create') return null;
      id = (c.arguments as Map)['id'] as int;
      m.setMockMethodCallHandler(MethodChannel('${_name}_$id'), (_) async {
        starts++;
        return null;
      });
      return 1;
    });
    m.setMockMethodCallHandler(const MethodChannel(_name), (_) async {
      return allowed;
    });
    addTearDown(() {
      m.setMockMethodCallHandler(SystemChannels.platform_views, null);
      m.setMockMethodCallHandler(const MethodChannel(_name), null);
    });
    Future<void> native(String method, String arg) => m.handlePlatformMessage(
      '${_name}_$id',
      const StandardMethodCodec().encodeMethodCall(MethodCall(method, arg)),
      (_) {},
    );
    Future<void> comeBack() async {
      t.binding.handleAppLifecycleStateChanged(AppLifecycleState.inactive);
      t.binding.handleAppLifecycleStateChanged(AppLifecycleState.resumed);
      await t.pumpAndSettle();
    }

    final codes = <String>[];
    final failing = <bool>[];
    await t.pumpWidget(
      MaterialApp(
        home: QrScanner(
          supported: true,
          onCode: codes.add,
          onFailing: failing.add,
          failure: (f) => Text('$f'),
        ),
      ),
    );
    await t.pumpAndSettle();
    expect(starts, 1);
    await native('code', 'kotoba-pair:x');
    expect(codes, ['kotoba-pair:x']);

    await native('failed', 'denied');
    await t.pump();
    expect(find.text('${CameraFailure.denied}'), findsOneWidget);
    await comeBack();
    expect(starts, 1, reason: 'still not allowed: must not ask again');
    allowed = true;
    await comeBack();
    expect(find.text('${CameraFailure.denied}'), findsNothing);
    expect(starts, 2);
    expect(failing, [true, false]);
  });
}
