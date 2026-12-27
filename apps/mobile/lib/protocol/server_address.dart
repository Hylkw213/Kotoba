/// Where a Kotoba server is: what the user types, or what the server answered
/// from. Pure Dart.
class ServerAddress {
  const ServerAddress(this.host, [this.port = defaultPort]);

  static const defaultPort = 47800;

  final String host;
  final int port;

  static final _re = RegExp(r'^([A-Za-z0-9._-]+)(?::(\d{1,5}))?$');

  /// The address in the QR code of a server's Settings > Server, or null when
  /// [raw] is something else.
  static ServerAddress? fromCode(String raw) {
    const scheme = 'kotoba-server://';
    final text = raw.trim();
    if (!text.startsWith(scheme)) return null;
    try {
      return parse(text.substring(scheme.length));
    } on FormatException {
      return null;
    }
  }

  /// Reads `192.168.1.20`, `shelf.local:47800`, also with `https://` in front
  /// or a path behind it. Throws a [FormatException] meant for people.
  static ServerAddress parse(String raw) {
    final text = raw
        .trim()
        .replaceFirst(RegExp(r'^[a-z]+://', caseSensitive: false), '')
        .replaceFirst(RegExp(r'/.*$'), '');
    final m = _re.firstMatch(text);
    final port = int.parse(m?.group(2) ?? '$defaultPort');
    if (m == null || port < 1 || port > 65535) {
      throw const FormatException(
        'Enter an address like 192.168.1.20 or shelf.local.',
      );
    }
    return ServerAddress(m.group(1)!, port);
  }

  /// Without the port when it is the usual one.
  @override
  String toString() => port == defaultPort ? host : '$host:$port';

  @override
  bool operator ==(Object other) =>
      other is ServerAddress && other.host == host && other.port == port;
  @override
  int get hashCode => Object.hash(host, port);
}
