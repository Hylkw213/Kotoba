/// The parsed `kotoba-pair:` URI from the desktop's QR code (v2: the desktop
/// dials the phone, so there are no hosts or port). Pure Dart.
class PairUri {
  const PairUri({
    required this.id,
    required this.name,
    required this.fp,
    required this.code,
  });

  final String id;
  final String name;

  /// Lowercase hex SHA-256 of the desktop cert DER, no colons.
  final String fp;
  final String code;

  static final _fpRe = RegExp(r'^[0-9a-f]{64}$');

  /// What a pairing link that was damaged on the way (cut off, mangled by
  /// a chat app) is told with.
  static const damaged =
      "That pairing link is damaged. Copy it again from Kotoba's Phone "
      'panel on your computer, or scan the code.';

  /// Throws [FormatException] (with a human-readable message) if [raw] is not
  /// a valid version-2 pairing URI.
  static PairUri parse(String raw) {
    final text = raw.trim();
    final Uri uri;
    try {
      uri = Uri.parse(text);
    } on FormatException {
      throw const FormatException('Not a Kotoba pairing link');
    }
    if (uri.scheme != 'kotoba-pair') {
      throw const FormatException('Not a Kotoba pairing link');
    }
    // Decoding the query is where a damaged link fails: a cut-off or
    // altered `%E0%A4` is no UTF-8, and `queryParameters` says so in a
    // FormatException not meant for people (#273).
    final Map<String, String> q;
    try {
      q = uri.queryParameters;
    } on FormatException {
      throw const FormatException(damaged);
    }
    if (q['v'] == '1') {
      throw const FormatException(
        'This pairing code is from an older Kotoba. Update Kotoba on your computer, then scan the new code.',
      );
    }
    if (q['v'] != '2') {
      throw const FormatException(
        'This code is from a newer Kotoba. Update this app, then scan again.',
      );
    }
    String need(String key) {
      final v = q[key];
      if (v == null || v.isEmpty) {
        throw const FormatException(
          "That isn't a complete pairing link. Copy it again from Kotoba's "
          'Phone panel.',
        );
      }
      return v;
    }

    final id = need('id');
    final name = need('name');
    final code = need('code');
    final fp = need('fp').toLowerCase().replaceAll(':', '');
    if (!_fpRe.hasMatch(fp)) {
      throw const FormatException('Pairing link has an invalid fingerprint');
    }
    return PairUri(id: id, name: name, fp: fp, code: code);
  }
}
