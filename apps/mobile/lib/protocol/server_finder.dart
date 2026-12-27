import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'pair_uri.dart';
import 'reverse_pool.dart' show certFingerprint;

/// Finds Kotoba servers on this network that a phone may pair with: a server
/// without a phone, or one whose phone lets another in
/// (`apps/desktop/src/phone/claim.js`).
///
/// Servers dial phones, never the other way round, so this listens where they
/// look (the same ports as [ReversePool]) and asks whoever connects for its
/// offer: its name and a code to pair with. The desktop app has none and is
/// left out. Unlike the pool this takes any certificate, because it doesn't
/// know the server yet; the one it came with is pinned in the [PairUri], so
/// pairing goes to the server that made the offer. Pure Dart.
class ServerFinder {
  ServerFinder({
    this.ports = const [47800, 47801, 47802, 47803],
    this.timeout = const Duration(seconds: 5),
    this.forgetAfter = const Duration(seconds: 30),
  });

  final List<int> ports;
  final Duration timeout;

  /// How long a server that stopped offering itself stays in [servers].
  final Duration forgetAfter;

  /// Offers asked for at the same time, at most.
  static const _maxAsking = 8;
  static const _maxOfferBytes = 4096;

  ServerSocket? _socket;
  Timer? _pruning;
  int _asking = 0;
  bool _wanted = false;
  final _changes = StreamController<void>.broadcast();
  final Map<String, (PairUri, DateTime)> _found = {};

  /// Fires when [servers] changed.
  Stream<void> get changes => _changes.stream;

  /// By name.
  List<PairUri> get servers =>
      [for (final (uri, _) in _found.values) uri]
        ..sort((a, b) => a.name.toLowerCase().compareTo(b.name.toLowerCase()));

  int? get port => _socket?.port;

  /// Quietly finds nothing when no port is free.
  Future<void> start() async {
    _wanted = true;
    for (final p in ports) {
      if (_socket != null || !_wanted) return;
      try {
        final s = await ServerSocket.bind(InternetAddress.anyIPv4, p);
        if (!_wanted || _socket != null) {
          await s.close();
          return;
        }
        _socket = s;
        s.listen((c) => unawaited(_ask(c)), onError: (Object _) {});
        _pruning = Timer.periodic(const Duration(seconds: 5), (_) => _prune());
      } on SocketException {
        continue;
      }
    }
  }

  /// Frees the port, so that pairing can listen on it. Keeps [servers].
  Future<void> stop() async {
    _wanted = false;
    _pruning?.cancel();
    _pruning = null;
    final s = _socket;
    _socket = null;
    await s?.close();
  }

  Future<void> close() async {
    await stop();
    await _changes.close();
  }

  void _changed() {
    if (!_changes.isClosed) _changes.add(null);
  }

  void _prune() {
    final before = _found.length;
    final oldest = DateTime.now().subtract(forgetAfter);
    _found.removeWhere((_, f) => f.$2.isBefore(oldest));
    if (_found.length != before) _changed();
  }

  Future<void> _ask(Socket raw) async {
    if (_asking >= _maxAsking) return raw.destroy();
    _asking++;
    HttpClient? http;
    try {
      final securing = SecureSocket.secure(
        raw,
        context: SecurityContext(withTrustedRoots: false),
        onBadCertificate: (_) => true, // pinned below
      );
      final tls = await securing.timeout(
        timeout,
        onTimeout: () {
          securing.then((s) => s.destroy(), onError: (Object _) {}).ignore();
          throw TimeoutException('No handshake');
        },
      );
      final cert = tls.peerCertificate;
      if (cert == null) return tls.destroy();
      http = HttpClient()
        ..findProxy = ((_) => 'DIRECT')
        ..connectionFactory = (_, _, _) =>
            Future.value(ConnectionTask.fromSocket(Future.value(tls), () {}));
      final offer = await _offer(http).timeout(timeout);
      if (offer == null || !_wanted) return;
      final uri = PairUri(
        id: offer.id,
        name: offer.name,
        fp: certFingerprint(cert),
        code: offer.code,
      );
      final known = _found[uri.fp]?.$1;
      _found[uri.fp] = (uri, DateTime.now());
      if (known?.name != uri.name || known?.code != uri.code) _changed();
    } catch (_) {
      raw.destroy(); // not a server, or it went away
    } finally {
      http?.close(force: true);
      _asking--;
    }
  }

  static Future<({String id, String name, String code})?> _offer(
    HttpClient http,
  ) async {
    final req = await http.getUrl(
      Uri.parse('http://kotoba-server/phone/v1/offer'),
    );
    final res = await (req..followRedirects = false).close();
    if (res.statusCode != 200) return null;
    final bytes = <int>[];
    await for (final part in res) {
      bytes.addAll(part);
      if (bytes.length > _maxOfferBytes) return null;
    }
    final j = jsonDecode(utf8.decode(bytes));
    if (j case {
      'desktop_id': final String id,
      'desktop_name': final String name,
      'code': final String code,
    }) {
      final shown = name.replaceAll(RegExp(r'\s+'), ' ').trim();
      return (
        id: id,
        name: shown.isEmpty
            ? 'Kotoba server'
            : String.fromCharCodes(shown.runes.take(60)),
        code: code,
      );
    }
    return null;
  }
}
