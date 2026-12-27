import 'dart:async';
import 'dart:collection';
import 'dart:io';

import 'package:crypto/crypto.dart';

import 'server_address.dart';

/// Lowercase hex SHA-256 of a certificate's DER bytes.
String certFingerprint(X509Certificate cert) =>
    sha256.convert(cert.der).toString();

/// The phone's side of the v2 transport (docs/phone-companion-plan.md, "the
/// desktop dials out"): a TCP listener the desktop connects to. Every accepted
/// socket is upgraded to TLS with the phone as the TLS *client*, pinned to the
/// desktop's certificate fingerprint (no trusted roots at all), and then
/// parked in an idle queue. HTTP requests take sockets from the queue
/// ([take]); the desktop is the HTTP server on the other end.
///
/// Abuse limits are per remote IP, so one LAN host opening silent connections
/// can only exhaust its own quota, never the real desktop's: at most
/// [maxPendingPerIp] concurrent handshakes and [maxStuckPerIp] timed-out ones
/// per address (a new connection from an address at its cap is dropped), with
/// larger global caps ([maxPending], [maxStuck]) as a safety net against many
/// addresses. An address that has completed a *pinned* handshake is trusted
/// (a small bounded set, forgotten on [stop]) and is exempt from the global
/// caps, so a crowd of strangers cannot starve the real desktop either.
/// Every accepted handshake is verified twice: `onBadCertificate` and an
/// explicit post-handshake check of the peer certificate's fingerprint.
///
/// With [addresses] it is the other way round: an always-on server listens and
/// the pool connects to it, keeping [_idleTarget] sockets ready like a desktop
/// would. Everything else is the same: we are the TLS client, and the
/// certificate is pinned.
///
/// Pure Dart. Nothing here knows about HTTP.
class ReversePool {
  ReversePool({
    required String fingerprint,
    this.ports = const [47800, 47801, 47802, 47803],
    this.handshakeTimeout = const Duration(seconds: 5),
    this.maxPending = 64,
    this.maxStuck = 256,
    this.maxPendingPerIp = 4,
    this.maxStuckPerIp = 8,
    this.maxIdle = 8,
    this.takeTimeout = const Duration(seconds: 10),
    List<ServerAddress> addresses = const [],
  }) : addresses = List.of(addresses),
       _fp = fingerprint.toLowerCase();

  final String _fp;

  /// Where the server may be (at home, over a VPN), the one that worked last
  /// first; empty for a desktop, which connects to us.
  final List<ServerAddress> addresses;
  bool get _dials => addresses.isNotEmpty;
  bool _dialing = false; // started, for a server
  int _dialsOut = 0;
  int _nextAddress = 0;
  int _failures = 0;
  Timer? _redial;
  static const _idleTarget = 2;
  static const _maxSockets = 16;

  /// A server's socket that waited longer than this isn't used any more. A
  /// server that restarted closed it, which can't be seen here (see
  /// [purgeIdle]), and unlike a desktop it doesn't bring a new one. Connecting
  /// takes a moment on a home network; a request on a dead socket fails.
  static const _staleAfter = Duration(seconds: 3);
  final _since = Expando<DateTime>();

  /// Ports tried in order; 0 means "any free port" (tests).
  final List<int> ports;
  final Duration handshakeTimeout;

  /// Global caps (all addresses together) on concurrent TLS handshakes and on
  /// handshakes that timed out but have not settled; connections beyond them
  /// are dropped, except from trusted addresses.
  final int maxPending;
  final int maxStuck;

  /// The same caps per remote address.
  final int maxPendingPerIp;
  final int maxStuckPerIp;

  /// Cap on parked idle sockets; the oldest is closed beyond it.
  final int maxIdle;

  /// How long an HTTP request waits for a socket from the desktop.
  final Duration takeTimeout;

  /// Connections one [createHttpClient] client opens at most. Below the
  /// desktop's 8 per phone, leaving room for the remote-control stream and
  /// short-lived clients (e.g. `synthesis/all`).
  static const maxClientConnections = 6;

  String get fingerprint => _fp;

  ServerSocket? _server;
  StreamSubscription<Socket>? _sub;
  int _pending = 0;
  int _stuck = 0;
  // Per remote address; entries are removed at zero so the maps stay small.
  final Map<String, int> _pendingBy = {};
  final Map<String, int> _stuckBy = {};
  // Addresses that completed a pinned handshake (insertion-ordered, bounded).
  final Set<String> _trusted = {};
  static const _maxTrusted = 16;
  bool _closed = false;
  final Queue<SecureSocket> _idle = Queue();
  final Set<SecureSocket> _leased = {};
  final Queue<Completer<SecureSocket>> _waiters = Queue();
  final _connected = StreamController<bool>.broadcast(sync: true);
  final _arrivals = StreamController<void>.broadcast(sync: true);
  final _listenerLost = StreamController<void>.broadcast(sync: true);
  bool _helloOk = false;
  bool _lastConnected = false;

  /// Reachable for the desktop, or connecting to the server.
  bool get isListening => _server != null || _dialing;
  int? get port => _server?.port;
  int get idleCount => _idle.length;
  int get leasedCount {
    _pruneLeased();
    return _leased.length;
  }

  bool get isClosed => _closed;

  /// Connected = a hello succeeded over the pool (and nothing failed since), and the pool still
  /// holds at least one live socket (idle or in use).
  bool get isConnected => _helloOk && (_idle.isNotEmpty || leasedCount > 0);

  /// A leased socket that the HTTP client destroyed doesn't always complete
  /// its `done` (seen in a stress run: 20 "leased" with 8 real connections),
  /// so closed ones are also dropped whenever the count is asked for.
  void _pruneLeased() {
    _leased.removeWhere((s) {
      try {
        s.remotePort; // throws on a closed socket
        return false;
      } catch (_) {
        return true;
      }
    });
  }

  /// Fires when the listening socket died on its own (the OS closed it);
  /// [isListening] is false again and [start] may be called.
  Stream<void> get listenerLost => _listenerLost.stream;

  /// Fires each time a new pinned socket joins the pool.
  Stream<void> get arrivals => _arrivals.stream;

  /// Completes once an idle socket is available (or throws [SocketException]
  /// after [timeout]). Does not take it.
  Future<void> whenAvailable(Duration timeout) async {
    if (_idle.isNotEmpty) return;
    final c = Completer<void>();
    final sub = _arrivals.stream.listen((_) {
      if (!c.isCompleted) c.complete();
    });
    try {
      await c.future.timeout(
        timeout,
        onTimeout: () =>
            throw const SocketException('No connection from the desktop'),
      );
    } finally {
      await sub.cancel();
    }
  }

  /// Emits whenever [isConnected] flips.
  Stream<bool> get connectedChanges => _connected.stream;

  /// The app calls this when a hello (or any authenticated request) succeeded.
  void noteHello() {
    _helloOk = true;
    _emit();
  }

  /// The desktop answered 401: forget the "hello succeeded" state.
  void clearHello() {
    _helloOk = false;
    _emit();
  }

  void _emit() {
    _topUp(); // a socket was taken, or is gone
    final c = isConnected;
    if (c != _lastConnected) {
      _lastConnected = c;
      if (!_connected.isClosed) _connected.add(c);
    }
  }

  /// Binds the first free port in [ports]. Throws [SocketException] if none.
  /// Idempotent while listening.
  Future<int> start() async {
    if (_closed) throw StateError('pool is closed');
    if (_dials) {
      _dialing = true;
      _failures = 0;
      _topUp();
      return addresses.first.port;
    }
    if (_server != null) return _server!.port;
    Object? last;
    for (final p in ports) {
      try {
        final s = await ServerSocket.bind(
          InternetAddress.anyIPv4,
          p,
          shared: false,
        );
        if (_closed) {
          await s.close();
          throw StateError('pool is closed');
        }
        _server = s;
        _sub = s.listen(
          _onAccept,
          onError: (_) {},
          onDone: () {
            if (!identical(_server, s)) return; // closed by stop()
            _server = null;
            _sub = null;
            if (!_listenerLost.isClosed) _listenerLost.add(null);
          },
          cancelOnError: false,
        );
        return s.port;
      } on SocketException catch (e) {
        last = e;
      }
    }
    throw last ?? const SocketException('no port to listen on');
  }

  /// Tries the server again now, instead of when it is next due: the network
  /// came back, the user asks, or [addresses] changed.
  void poke() {
    _failures = _nextAddress = 0;
    _redial?.cancel();
    _redial = null;
    _topUp();
  }

  void _topUp() {
    if (!_dialing || _closed || _redial != null) return;
    final waiting = _waiters.where((w) => !w.isCompleted).length;
    while (_idle.length + _dialsOut < _idleTarget + waiting &&
        _idle.length + _dialsOut + leasedCount < _maxSockets) {
      _dialsOut++;
      unawaited(_dialOnce());
    }
  }

  Future<void> _dialOnce() async {
    final at = addresses[_nextAddress % addresses.length];
    final before = _made;
    try {
      final raw = await Socket.connect(
        at.host,
        at.port,
        timeout: handshakeTimeout,
      );
      await _handshake(raw, at.host);
    } catch (_) {}
    _dialsOut--;
    if (_made > before) {
      _failures = 0;
      if (addresses.remove(at)) addresses.insert(0, at);
      _nextAddress = 0;
      _topUp();
    } else if (_dialing && !_closed && _redial == null) {
      // Both sockets that were tried fail: one of them plans the next try.
      _nextAddress++;
      _failures++;
      final s = _failures < addresses.length ? 0 : 1 << _failures.clamp(0, 4);
      _redial = Timer(Duration(seconds: s.clamp(0, 15)), () {
        _redial = null;
        _topUp();
      });
    }
  }

  int _made = 0; // pinned sockets so far

  /// Frees the port, but keeps the sockets that are there for a last request.
  Future<void> stopAccepting() async {
    _dialing = false;
    _redial?.cancel();
    _redial = null;
    final s = _server;
    _server = null;
    await _sub?.cancel();
    _sub = null;
    try {
      await s?.close();
    } catch (_) {}
  }

  /// Stops accepting and drops every socket; [start] may be called again.
  /// Sockets currently leased to HTTP requests are destroyed too.
  Future<void> stop() async {
    await stopAccepting();
    for (final k in _idle.toList()) {
      k.destroy();
    }
    _idle.clear();
    for (final k in _leased.toList()) {
      k.destroy();
    }
    _leased.clear();
    _helloOk = false;
    _trusted.clear();
    _emit();
  }

  /// Destroys every parked socket. Called after an I/O error on a pooled
  /// connection: a socket the desktop closed while idle cannot be noticed
  /// until it is used, so when one is found dead its siblings are suspect
  /// (desktop restarted / slept). A live desktop redials within moments.
  void purgeIdle() {
    for (final k in _idle.toList()) {
      k.destroy();
    }
    _idle.clear();
    _emit();
  }

  /// Permanently shuts the pool down (also fails pending [take]s).
  Future<void> close() async {
    _closed = true;
    await stop();
    for (final w in _waiters.toList()) {
      if (!w.isCompleted) w.completeError(const SocketException('pool closed'));
    }
    _waiters.clear();
    await _connected.close();
    await _arrivals.close();
    await _listenerLost.close();
  }

  static void _inc(Map<String, int> m, String ip) => m[ip] = (m[ip] ?? 0) + 1;

  static void _dec(Map<String, int> m, String ip) {
    final n = (m[ip] ?? 0) - 1;
    if (n <= 0) {
      m.remove(ip);
    } else {
      m[ip] = n;
    }
  }

  void _onAccept(Socket raw) {
    final String ip;
    try {
      ip = raw.remoteAddress.address;
    } catch (_) {
      raw.destroy();
      return;
    }
    final trusted = _trusted.contains(ip);
    if ((_pendingBy[ip] ?? 0) >= maxPendingPerIp ||
        (_stuckBy[ip] ?? 0) >= maxStuckPerIp ||
        (!trusted && (_pending >= maxPending || _stuck >= maxStuck))) {
      raw.destroy();
      return;
    }
    _pending++;
    _inc(_pendingBy, ip);
    unawaited(
      _handshake(raw, ip).whenComplete(() {
        _pending--;
        _dec(_pendingBy, ip);
      }),
    );
  }

  Future<void> _handshake(Socket raw, String ip) async {
    SecureSocket? tls;
    try {
      raw.setOption(SocketOption.tcpNoDelay, true);
      // Best effort (Linux/Android constants): have the kernel reap a peer
      // that vanished mid-handshake, since a pending handshake cannot be
      // cancelled from Dart once it has started.
      for (final o in const [(1, 9, 1), (6, 4, 10), (6, 5, 5), (6, 6, 3)]) {
        try {
          raw.setRawOption(RawSocketOption.fromInt(o.$1, o.$2, o.$3));
        } catch (_) {}
      }
      final f = SecureSocket.secure(
        raw,
        context: SecurityContext(withTrustedRoots: false),
        onBadCertificate: (c) => certFingerprint(c) == _fp,
      );
      try {
        tls = await f.timeout(handshakeTimeout);
      } on TimeoutException {
        // `SecureSocket.secure` detaches the socket, so it cannot be closed
        // from here until the handshake settles. Stop waiting (a silent peer
        // must not block the queue), count it as stuck so they stay bounded,
        // and destroy the socket if it ever completes.
        _stuck++;
        _inc(_stuckBy, ip);
        f.then((s) => s.destroy(), onError: (Object _) {}).whenComplete(() {
          _stuck--;
          _dec(_stuckBy, ip);
        });
        return;
      }
      // Verify the pin after the handshake, not only inside onBadCertificate:
      // that callback runs once per chain error, so a forged chain [attacker
      // leaf, real desktop cert] makes it see the pinned cert and say yes;
      // rejection would then rest solely on BoringSSL also reporting the
      // leaf's signature failure. The peer certificate (the leaf) must itself
      // be the pinned one.
      final peer = tls.peerCertificate;
      if (peer == null || certFingerprint(peer) != _fp) {
        tls.destroy();
        return;
      }
    } catch (_) {
      try {
        raw.destroy();
      } catch (_) {}
      return;
    }
    if (_closed || !isListening) {
      tls.destroy();
      return;
    }
    _trusted.add(ip);
    if (_trusted.length > _maxTrusted) _trusted.remove(_trusted.first);
    _made++;
    _offer(tls);
  }

  void _offer(SecureSocket s) {
    // Hand it straight to a waiter if one is queued.
    while (_waiters.isNotEmpty) {
      final w = _waiters.removeFirst();
      if (!w.isCompleted) {
        _lease(s);
        w.complete(s);
        return;
      }
    }
    _since[s] = DateTime.now();
    _idle.addLast(s);
    if (!_arrivals.isClosed) _arrivals.add(null);
    while (_idle.length > maxIdle) {
      _idle.removeFirst().destroy();
    }
    // A parked socket that errors or closes is dropped. `done` only fires on
    // the write side/close, so also watch it for errors.
    s.done.then((_) => _drop(s), onError: (_) => _drop(s));
    _emit();
  }

  void _lease(SecureSocket s) {
    _leased.add(s);
    s.done.then((_) => _release(s), onError: (_) => _release(s));
  }

  void _release(SecureSocket s) {
    _leased.remove(s);
    _emit();
  }

  void _drop(SecureSocket s) {
    _idle.remove(s);
    _emit();
  }

  /// An idle pooled socket, or one that arrives within [timeout]. The caller
  /// owns it (the HTTP client closes it when done).
  ///
  /// The newest first: after the link dropped (out of Wi-Fi), the older ones
  /// can be half-open, never seen to close, and a request over one only
  /// times out, while the desktop drops the fresh ones it dialled meanwhile
  /// for want of a request (#345). The old ones age out through [maxIdle].
  Future<SecureSocket> take({Duration timeout = const Duration(seconds: 10)}) {
    while (_idle.isNotEmpty) {
      final s = _idle.removeLast();
      if (_dials && DateTime.now().difference(_since[s]!) > _staleAfter) {
        s.destroy();
        continue;
      }
      // Skip sockets already known to be dead.
      try {
        s.remotePort; // throws on a closed socket
      } catch (_) {
        s.destroy();
        continue;
      }
      _lease(s);
      _emit();
      return Future.value(s);
    }
    final w = Completer<SecureSocket>();
    _waiters.addLast(w);
    _topUp();
    return w.future.timeout(
      timeout,
      onTimeout: () {
        _waiters.remove(w);
        throw SocketException(
          'No connection from the desktop within ${timeout.inSeconds}s',
        );
      },
    );
  }

  /// An [HttpClient] whose connections are pool sockets. The pool sockets are
  /// already TLS, so the URLs are plain `http://`.
  ///
  /// At most [maxClientConnections] connections at once: the desktop keeps
  /// at most 8 sockets per phone (`maxPerEndpoint` in
  /// `apps/desktop/src/phone/dialer.js`), and a request whose [take] asks
  /// for a socket beyond that waits for one that never comes and fails after
  /// [takeTimeout] (seen with several books downloading at once). Past the
  /// cap, requests wait inside the client for one of its own connections.
  HttpClient createHttpClient({int maxConnections = maxClientConnections}) {
    final c = HttpClient();
    c.maxConnectionsPerHost = maxConnections;
    c.findProxy = (_) => 'DIRECT';
    c.autoUncompress = false;
    c.connectionFactory = (uri, proxyHost, proxyPort) {
      final socket = take(timeout: takeTimeout);
      // A request that gave up (its own timeout, a cancel) never listens to
      // this future; without this its "No connection from the desktop"
      // error would escape as an uncaught exception.
      socket.ignore();
      return Future.value(ConnectionTask.fromSocket(socket, () {}));
    };
    return c;
  }
}
