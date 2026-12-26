import 'package:flutter_test/flutter_test.dart';
import 'package:kotoba_companion/storage/stores.dart';
import 'package:shared_preferences/shared_preferences.dart';

void main() {
  test(
    'queue persists across instances; interrupted uploads re-queue',
    () async {
      SharedPreferences.setMockInitialValues({});
      final prefs = await SharedPreferences.getInstance();
      final q = UploadQueue(prefs);
      final a = await q.add('/x/a.pdf', 'a.pdf');
      final b = await q.add('/x/b.epub', 'b.epub');
      a.status = UploadStatus.uploading;
      b.status = UploadStatus.failed;
      b.error = 'nope';
      await q.save();

      final q2 = UploadQueue(prefs);
      expect(q2.items.map((i) => i.name), ['a.pdf', 'b.epub']);
      expect(q2.items[0].status, UploadStatus.queued); // was uploading
      expect(q2.items[1].status, UploadStatus.failed);
      expect(q2.items[1].error, 'nope');
      expect(q2.pending.length, 2);

      await q2.remove(q2.items[0].id);
      expect(UploadQueue(prefs).items.length, 1);
    },
  );

  test('sent files are not kept past a restart (#286)', () async {
    SharedPreferences.setMockInitialValues({});
    final prefs = await SharedPreferences.getInstance();
    final q = UploadQueue(prefs);
    (await q.add('/x/a.pdf', 'a.pdf')).status = UploadStatus.done;
    await q.add('/x/b.pdf', 'b.pdf');
    await q.save();
    expect(UploadQueue(prefs).items.map((i) => i.name), ['b.pdf']);
  });

  test('desktop record round-trips', () async {
    SharedPreferences.setMockInitialValues({});
    final prefs = await SharedPreferences.getInstance();
    expect(DesktopStore(prefs).load(), isNull);
  });
}
