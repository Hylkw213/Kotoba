import 'package:flutter/foundation.dart';

/// Bottom tab indices, in display order. The app opens on the Library: the
/// books on this phone. The computer's books open from its name in the
/// Library's bar; what comes from it is followed in Downloads (#344).
const int kLibraryTab = 0, kDownloadsTab = 1, kSettingsTab = 2;

/// Selected bottom tab (one of the k*Tab constants); screens pushed above the
/// shell switch it (e.g. the player's "View" action jumps to the Library).
final ValueNotifier<int> homeTab = ValueNotifier<int>(kLibraryTab);
