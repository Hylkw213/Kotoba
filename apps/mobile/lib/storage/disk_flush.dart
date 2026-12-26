import 'dart:ffi';
import 'dart:io';
import 'dart:isolate';

/// Has the system write everything saved so far to the disk (`sync(2)`), on
/// a helper isolate: it can take a second. One flush for many small files,
/// where flushing each of them costs a phone about 15 ms a file.
Future<void> flushDisk() async {
  if (!Platform.isAndroid && !Platform.isLinux) return;
  try {
    await Isolate.run(_sync);
  } catch (_) {
    // Not durable yet, which only a loss of power can tell.
  }
}

void _sync() => DynamicLibrary.process()
    .lookupFunction<Void Function(), void Function()>('sync')();
