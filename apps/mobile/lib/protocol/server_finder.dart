import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'reverse_pool.dart' show certFingerprint;
import 'server_address.dart';

/// A server that answered: who it says it is, and the certificate it did so
/// with, which is pinned from then on.
class ServerInfo {
  const ServerInfo({
    required this.id,
    required this.name,
    required this.fp,
    required this.address,
  });
  final String id;
  final String name;

  /// Lowercase hex SHA-256 of its certificate.
  final String fp;
  final ServerAddress address;
}

/// Finds Kotoba's always-on servers (`apps/desktop/src/phone/listener.js`) on
/// this network, so that nobody has to type an address: asks the network by
/// UDP broadcast who is there, then asks each one over TLS who it is ([ask]).
/// Pure Dart.
class ServerFinder {
  ServerFinder({
    this.port = ServerAddress.defaultPort,
    this.every = const Duration(seconds: 2),
    this.forgetAfter = const Duration(seconds: 15),
    this.targets,
  });

  /// Where servers answer. One with another port has to be typed.
  final int port;
  final Duration every;

  /// How long a server that stopped answering stays in [servers].
  final Duration forgetAfter;

  /// Asked instead of the broadcast addresses (tests).
  final List<InternetAddress>? targets;

  static const _question = 'kotoba-server?';
  static const _maxAsking = 8;
  static const _maxBytes = 4096;

  /// One for each address asked: Dart closes a socket for good when it sends
  /// to one there is no route to, such as the general broadcast address on a
  /// network without internet.
  final Map<InternetAddress, RawDatagramSocket> _sockets = {};
  Timer? _timer;
  bool _wanted = false;
  final _asking = <ServerAddress>{};
  final _changes = StreamController<void>.broadcast();
  final Map<String, (ServerInfo, DateTime)> _found = {}; // by certificate

  /// Fires when [servers] changed.
  Stream<void> get changes => _changes.stream;

  /// By name.
  List<ServerInfo> get servers =>
      [for (final (s, _) in _found.values) s]
        ..sort((a, b) => a.name.toLowerCase().compareTo(b.name.toLowerCase()));

  /// Quietly finds nothing without a network.
  Future<void> start() async {
    if (_wanted) return;
    _wanted = true;
    _timer = Timer.periodic(every, (_) => unawaited(_look()));
    await _look();
  }

  Future<void> close() async {
    _wanted = false;
    _timer?.cancel();
    for (final s in _sockets.values.toList()) {
      s.close();
    }
    _sockets.clear();
    await _changes.close();
  }

  Future<void> _look() async {
    final oldest = DateTime.now().subtract(forgetAfter);
    final before = _found.length;
    _found.removeWhere((_, f) => f.$2.isBefore(oldest));
    if (_found.length != before) _changed();
    for (final to in targets ?? await _broadcasts()) {
      try {
        final socket = _sockets[to] ?? await _open(to);
        socket?.send(utf8.encode(_question), to, port);
      } catch (_) {} // no network
    }
  }

  Future<RawDatagramSocket?> _open(InternetAddress to) async {
    final s = await RawDatagramSocket.bind(InternetAddress.anyIPv4, 0);
    if (!_wanted || _sockets.containsKey(to)) {
      s.close();
      return null;
    }
    void gone() {
      if (identical(_sockets[to], s)) _sockets.remove(to);
    }

    s.broadcastEnabled = true;
    s.listen(
      (e) {
        if (e != RawSocketEvent.read) return;
        for (var d = s.receive(); d != null; d = s.receive()) {
          unawaited(_onAnswer(d));
        }
      },
      onError: (Object _) => gone(),
      onDone: gone,
    );
    return _sockets[to] = s;
  }

  /// The general broadcast address, and that of each network as a /24: some
  /// phones send the general one out over mobile data only.
  static Future<List<InternetAddress>> _broadcasts() async {
    final out = {'255.255.255.255'};
    try {
      final all = await NetworkInterface.list(type: InternetAddressType.IPv4);
      for (final a in all.expand((i) => i.addresses)) {
        out.add('${a.address.substring(0, a.address.lastIndexOf('.'))}.255');
      }
    } catch (_) {}
    return [for (final a in out) InternetAddress(a)];
  }

  void _changed() {
    if (!_changes.isClosed) _changes.add(null);
  }

  Future<void> _onAnswer(Datagram d) async {
    final ServerAddress at;
    try {
      final j = jsonDecode(utf8.decode(d.data));
      if (j case {'kotoba': 1, 'port': final int p} when p > 0 && p < 65536) {
        at = ServerAddress(d.address.address, p);
      } else {
        return;
      }
    } catch (_) {
      return; // something else
    }
    if (_asking.length >= _maxAsking || !_asking.add(at)) return;
    try {
      final s = await ask(at);
      if (!_wanted) return;
      final known = _found[s.fp]?.$1;
      // On two networks at once: stay with the first.
      final keep = known != null && known.name == s.name ? known : s;
      _found[s.fp] = (keep, DateTime.now());
      if (!identical(keep, known)) _changed();
    } catch (_) {
      // it went away
    } finally {
      _asking.remove(at);
    }
  }

  /// Asks the server at [address] who it is. Throws a [SocketException] or
  /// [TimeoutException] when nothing answers there, and a [FormatException]
  /// when something else than a Kotoba server does.
  static Future<ServerInfo> ask(
    ServerAddress address, {
    Duration timeout = const Duration(seconds: 5),
  }) async {
    final raw = await Socket.connect(
      address.host,
      address.port,
      timeout: timeout,
    );
    HttpClient? http;
    try {
      return await () async {
        final SecureSocket tls;
        try {
          tls = await SecureSocket.secure(
            raw,
            context: SecurityContext(withTrustedRoots: false),
            onBadCertificate: (_) => true, // pinned by whoever signs in
          );
        } on TlsException {
          throw const FormatException('no TLS');
        }
        final cert = tls.peerCertificate;
        if (cert == null) throw const FormatException('no certificate');
        http = HttpClient()
          ..findProxy = ((_) => 'DIRECT')
          ..connectionFactory = (_, _, _) =>
              Future.value(ConnectionTask.fromSocket(Future.value(tls), () {}));
        final req = await http!.getUrl(
          Uri.parse('http://kotoba-server/phone/v1/server'),
        );
        final HttpClientResponse res;
        try {
          res = await (req..followRedirects = false).close();
        } on HttpException {
          throw const FormatException('no HTTP');
        }
        if (res.statusCode != 200) throw const FormatException('no server');
        final bytes = <int>[];
        await for (final part in res) {
          bytes.addAll(part);
          if (bytes.length > _maxBytes) throw const FormatException('too much');
        }
        if (jsonDecode(utf8.decode(bytes)) case {
          'desktop_id': final String id,
          'desktop_name': final String name,
        }) {
          final shown = name.replaceAll(RegExp(r'\s+'), ' ').trim();
          return ServerInfo(
            id: id,
            name: shown.isEmpty
                ? 'Kotoba server'
                : String.fromCharCodes(shown.runes.take(60)),
            fp: certFingerprint(cert),
            address: address,
          );
        }
        throw const FormatException('no server');
      }().timeout(timeout);
    } finally {
      http?.close(force: true);
      raw.destroy();
    }
  }
}
