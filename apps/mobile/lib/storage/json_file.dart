import 'dart:convert';
import 'dart:io';
import 'dart:isolate';

/// Files at least this big are read and parsed on a helper isolate, so a
/// big book's chunk list or text doesn't stall the UI for a few frames.
const kOffloadBytes = 256 * 1024;

/// Reads the JSON file at [path] and turns it into a [T] with [convert];
/// on a helper isolate when the file is big ([kOffloadBytes]), where the
/// result comes back without being copied. Throws like [File.readAsString]
/// and [jsonDecode] do.
///
/// [convert] runs on that isolate: it must be a top-level or static
/// function (or a closure that captures nothing that can't be sent).
Future<T> readJsonFile<T>(String path, T Function(Object? json) convert) async {
  final f = File(path);
  if (await f.length() < kOffloadBytes) {
    return convert(jsonDecode(await f.readAsString()));
  }
  return Isolate.run(() => convert(jsonDecode(File(path).readAsStringSync())));
}
