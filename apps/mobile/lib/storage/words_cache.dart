import 'dart:io';

import 'package:path_provider/path_provider.dart';

/// Where the word list as last seen is kept, to read it offline (#325).
Future<File> savedWordsFile() async =>
    File('${(await getApplicationSupportDirectory()).path}/words.json');

/// The list belongs to the computer: gone with it.
Future<void> forgetSavedWords() async {
  try {
    await (await savedWordsFile()).delete();
  } catch (_) {
    // None kept.
  }
}
