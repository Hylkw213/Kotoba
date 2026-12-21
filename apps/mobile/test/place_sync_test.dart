// #215: a player that stays "playing" without moving (just_audio at the end
// of a file, #214) must not keep re-saving or re-pushing its place.
import 'package:flutter_test/flutter_test.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'player_test.dart' show FakeApi, FakeBackend, makeController;

void main() {
  testWidgets('an unchanged place is saved and pushed once, not on every '
      'tick', (tester) async {
    final b = FakeBackend();
    final api = FakeApi();
    final c = await makeController(b, api: api);
    final prefs = await SharedPreferences.getInstance();
    await c.play();
    b.emitPosition(29900); // the end of the file; "playing" stays true
    await tester.pump(const Duration(minutes: 1, seconds: 1));
    final puts = api.puts.length;
    expect(puts, greaterThan(0));
    final saved = prefs.getString('player.pos.e1');
    expect(saved, isNotNull);

    // The computer's place is moved meanwhile; minutes go by.
    for (var i = 0; i < 5; i++) {
      await tester.pump(const Duration(minutes: 1));
    }
    expect(api.puts, hasLength(puts)); // nothing pushed over it
    // Same place, same save time: the phone doesn't look newer.
    expect(prefs.getString('player.pos.e1'), saved);

    // A real move is saved and pushed again.
    await c.seekTo(15000);
    await tester.pump(const Duration(minutes: 1));
    expect(api.puts.length, greaterThan(puts));
    expect(prefs.getString('player.pos.e1'), isNot(saved));
    await c.pause();
  });
}
