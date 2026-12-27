import 'dart:async';
import 'dart:io';

import 'package:crypto/crypto.dart';
import 'package:flutter/foundation.dart';
import 'package:path/path.dart' as p;

import 'models.dart';

class ModelDownloadFailed implements Exception {
  const ModelDownloadFailed(this.message);
  final String message;
  @override
  String toString() => message;
}

/// The translation models on the phone: `<base>/translation_models/<pack>/`.
/// A file has its own name only once it is whole and checked; until then it
/// is `.part`, and a stopped download goes on from there.
class ModelStore extends ChangeNotifier {
  ModelStore({required Directory baseDir, HttpClient Function()? client})
    : dir = Directory(p.join(baseDir.path, 'translation_models')),
      _client = client ?? HttpClient.new;
  final Directory dir;
  final HttpClient Function() _client;

  String pathOf(ModelPack pack) => p.join(dir.path, pack.id);
  File _file(ModelPack pack, ModelFile f) => File(p.join(pathOf(pack), f.name));
  File _part(ModelPack pack, ModelFile f) =>
      File('${_file(pack, f).path}.part');

  static int _length(File f) => f.existsSync() ? f.lengthSync() : 0;

  bool has(ModelPack pack) =>
      pack.files.every((f) => _length(_file(pack, f)) == f.bytes);

  /// What [pack] takes up now, half a download included.
  int bytesOf(ModelPack pack) => pack.files.fold(
    0,
    (n, f) => n + _length(_file(pack, f)) + _length(_part(pack, f)),
  );

  /// The packs being fetched, 0 to 1.
  final progress = <String, double>{};
  final _stopped = <String>{};

  void stop(ModelPack pack) => _stopped.add(pack.id);

  /// Fetches what is missing of [pack]. False when [stop]ped.
  Future<bool> download(ModelPack pack) async {
    if (progress.containsKey(pack.id)) return false;
    _stopped.remove(pack.id);
    progress[pack.id] = bytesOf(pack) / pack.bytes;
    notifyListeners();
    final client = _client()..connectionTimeout = const Duration(seconds: 20);
    try {
      await Directory(pathOf(pack)).create(recursive: true);
      for (final f in pack.files) {
        if (_length(_file(pack, f)) == f.bytes) continue;
        if (!await _fetch(client, pack, f)) return false;
      }
      return true;
    } on ModelDownloadFailed {
      rethrow;
    } on FileSystemException {
      throw const ModelDownloadFailed(
        "Couldn't save it. Is there enough space on this phone?",
      );
    } catch (_) {
      throw const ModelDownloadFailed(
        'The download stopped. Check your connection and try again.',
      );
    } finally {
      client.close(force: true);
      progress.remove(pack.id);
      notifyListeners();
    }
  }

  Future<bool> _fetch(HttpClient client, ModelPack pack, ModelFile f) async {
    final part = _part(pack, f);
    var at = _length(part);
    if (at > f.bytes) {
      await part.delete();
      at = 0;
    }
    if (at < f.bytes) {
      final q = await client.getUrl(Uri.parse(f.url));
      if (at > 0) q.headers.set(HttpHeaders.rangeHeader, 'bytes=$at-');
      final r = await q.close();
      if (r.statusCode != 200 && r.statusCode != 206) {
        throw ModelDownloadFailed('The server answered ${r.statusCode}.');
      }
      if (r.statusCode == 200) at = 0; // it starts from the beginning
      final out = part.openSync(
        mode: at == 0 ? FileMode.write : FileMode.append,
      );
      try {
        var shown = DateTime.now();
        await for (final b in r.timeout(const Duration(seconds: 30))) {
          if (_stopped.contains(pack.id)) return false;
          await out.writeFrom(b);
          final now = DateTime.now();
          if (now.difference(shown).inMilliseconds < 250) continue;
          shown = now;
          progress[pack.id] = bytesOf(pack) / pack.bytes;
          notifyListeners();
        }
      } finally {
        await out.close();
      }
    }
    final path = part.path;
    final sum = await compute(_sha256, path);
    if (sum != f.sha256) {
      await part.delete();
      throw const ModelDownloadFailed(
        'The download was damaged. Please try again.',
      );
    }
    await part.rename(_file(pack, f).path);
    return true;
  }

  Future<void> delete(ModelPack pack) async {
    stop(pack);
    final d = Directory(pathOf(pack));
    if (await d.exists()) await d.delete(recursive: true);
    notifyListeners();
  }
}

Future<String> _sha256(String path) async =>
    (await sha256.bind(File(path).openRead()).first).toString();
