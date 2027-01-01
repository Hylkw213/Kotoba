// Desktop settings changed on the phone while offline: saved at once, sent
// to the desktop on reconnect, and not overwritten by its older values.
import 'package:flutter_test/flutter_test.dart';
import 'package:kotoba_companion/protocol/kotoba_api.dart';
import 'package:kotoba_companion/state/app_state.dart';
import 'package:kotoba_companion/storage/stores.dart';
import 'package:shared_preferences/shared_preferences.dart';

class _Api extends KotobaApi {
  _Api(this.desktop);
  final Map<String, Object> desktop;
  final puts = <Map<String, Object>>[];
  bool down = false;

  @override
  Future<Map<String, dynamic>> getSettings() async {
    if (down) throw Exception('unreachable');
    return {...desktop};
  }

  @override
  Future<void> putSettings(Map<String, Object> values) async {
    if (down) throw Exception('unreachable');
    puts.add(values);
    desktop.addAll(values);
  }
}

class _App extends AppState {
  _App(SharedPreferences p)
    : super(
        desktopStore: DesktopStore(p),
        credentialStore: MemoryCredentialStore(),
      );
  bool online = false;
  @override
  bool get isConnected => online;
}

void main() {
  late _App app;
  late _Api api;

  setUp(() async {
    SharedPreferences.setMockInitialValues({});
    app = _App(await SharedPreferences.getInstance());
    api = _Api({
      'auto_rewind': true,
      'skip_back_s': 15,
      'skip_forward_s': 30,
      'start_at_body': true,
    });
  });

  test('offline changes apply at once and are kept as pending', () async {
    await app.setStartAtBody(false);
    await app.setAutoRewind(false);
    expect(app.startAtBody, isFalse);
    expect(app.autoRewind, isFalse);
    expect(app.pendingSettings, {'start_at_body', 'auto_rewind'});
  });

  test('on reconnect: pending changes go first, the rest is read', () async {
    await app.setAutoRewind(false);
    api.desktop['start_at_body'] = false; // changed on the desktop meanwhile
    app
      ..api = api
      ..online = true;
    await app.syncSettings();
    expect(api.puts, [
      {'auto_rewind': false},
    ]);
    expect(app.autoRewind, isFalse);
    expect(app.startAtBody, isFalse);
    expect(app.pendingSettings, isEmpty);
  });

  test('a skip time an older version left pending is not sent, and does not '
      'hold up the rest', () async {
    SharedPreferences.setMockInitialValues({
      'settings_pending': ['auto_rewind', 'skip_back_s'],
      'auto_rewind': false,
      'skip_back_s': 45,
    });
    app = _App(await SharedPreferences.getInstance())
      ..api = api
      ..online = true;
    await app.syncSettings();
    expect(api.puts, [
      {'auto_rewind': false},
    ]);
    expect(app.pendingSettings, isEmpty);
  });

  test('a change while connected is sent right away', () async {
    app
      ..api = api
      ..online = true;
    await app.setStartAtBody(false);
    expect(api.puts, [
      {'start_at_body': false},
    ]);
    expect(app.pendingSettings, isEmpty);
  });

  test(
    'a failed send stays pending and the desktop value does not win',
    () async {
      app
        ..api = api
        ..online = true;
      api.down = true;
      await app.setAutoRewind(false);
      expect(app.pendingSettings, {'auto_rewind'});
      await app.syncSettings();
      expect(app.autoRewind, isFalse);
      api.down = false;
      await app.syncSettings();
      expect(api.desktop['auto_rewind'], isFalse);
      expect(app.pendingSettings, isEmpty);
    },
  );

  test('forgetting the desktop drops its pending changes', () async {
    await app.setAutoRewind(false);
    await app.forget();
    expect(app.pendingSettings, isEmpty);
  });
}
