import 'dart:async';
import 'dart:io';

import 'package:flutter/foundation.dart' show listEquals;
import 'package:flutter/widgets.dart';

import '../logic/prepare_estimate.dart' show primaryLanguage;
import '../platform.dart';
import '../protocol/kotoba_api.dart';
import '../protocol/models.dart';
import '../protocol/pair_uri.dart';
import '../protocol/reverse_pool.dart';
import '../protocol/server_address.dart';
import '../protocol/server_finder.dart';
import '../storage/stores.dart';

/// `searching` = paired, listening, but the desktop has not connected yet.
enum ConnStatus { unpaired, connecting, connected, searching, revoked }

/// Pairing + connection state. Owns the paired-desktop record, credentials,
/// the [ReversePool] (the phone listens, the desktop dials in) and the
/// current [KotobaApi] built on it.
///
/// The pool listens only while the app is in the foreground or a transfer
/// runs ([holdListening]); otherwise nothing listens.
class AppState extends ChangeNotifier with WidgetsBindingObserver {
  AppState({
    required this.desktopStore,
    required this.credentialStore,
    this.deviceName = 'Android phone',
    this.ports = const [47800, 47801, 47802, 47803],
    this.helloRetry = const Duration(seconds: 3),
    this.lostGrace = const Duration(seconds: 4),
    this.pairingWait = const Duration(minutes: 2),
    this.listenRetryMin = const Duration(seconds: 1),
    this.listenRetryMax = const Duration(seconds: 15),
    this.network,
    this.makeFinder = ServerFinder.new,
    this.livenessInterval = const Duration(seconds: 5),
    this.livenessTimeout = const Duration(seconds: 3),
  });

  /// Looks for a server that moved (tests inject one).
  final ServerFinder Function() makeFinder;

  /// Android's connectivity changes (null in tests unless injected).
  final NetworkWatcher? network;

  /// While connected, how often a short hello checks the link is alive, and
  /// how long it may take. A dead link flips to searching within about
  /// `livenessInterval + livenessTimeout`.
  final Duration livenessInterval;
  final Duration livenessTimeout;

  final DesktopStore desktopStore;
  final CredentialStore credentialStore;

  /// Shown on the desktop for this phone; looked up after the first frame
  /// (it is not needed before pairing).
  String deviceName;

  /// Ports the pool tries (tests inject `[0]` for an ephemeral one).
  final List<int> ports;
  final Duration helloRetry;

  /// How long the pool may be empty before a connected app flips to searching
  /// (the desktop redials replacements within a moment).
  final Duration lostGrace;
  final Duration pairingWait;

  /// Backoff (doubling) between attempts to re-open a listener that failed to
  /// bind or died while it is wanted.
  final Duration listenRetryMin;
  final Duration listenRetryMax;
  Timer? _listenRetry;
  Duration? _listenBackoff;
  StreamSubscription<void>? _lostSub;

  DesktopRecord? desktop;
  Credentials? credentials;
  ConnStatus status = ConnStatus.unpaired;
  KotobaApi? api;
  ReversePool? pool;
  ReversePool? _pairPool;

  /// Set when no port could be bound (shown by the banner).
  String? listenError;

  /// Bumped when the library on the desktop probably changed (e.g. upload).
  int libraryVersion = 0;

  bool _foreground = true;
  int _holds = 0;

  /// How many [holdListening] holds are out (tests).
  @visibleForTesting
  int get listenHolds => _holds;
  bool _pairing = false;
  bool _helloInFlight = false;
  bool _disposed = false;
  Timer? _helloTimer;
  Timer? _lostTimer;
  Timer? _livenessTimer;
  StreamSubscription<bool>? _netSub;
  bool _livenessInFlight = false;

  /// False while the phone has no Wi-Fi/LAN at all.
  bool networkUp = true;
  StreamSubscription<void>? _arrivalSub;
  StreamSubscription<bool>? _connSub;
  Completer<void>? _pairAbort;

  /// Called when the pairing is dropped (forget) or replaced by a different
  /// desktop, so per-pairing leftovers (pending position syncs) can go.
  Future<void> Function()? onPairingReset;

  bool get isPaired => desktop != null && credentials != null;
  bool get isConnected => status == ConnStatus.connected && api != null;

  /// The desktop's version of Kotoba when it was last in reach: null = not
  /// known yet, '' = it doesn't say (0.2.0 or older).
  String? get desktopVersion => desktopStore.desktopVersion;

  /// Whether the computer can make a file of only some chapters. Every
  /// version that tells its number can (#92); older ones would silently make
  /// the whole book. False while it isn't known yet.
  bool get canPickChapters => desktopVersion?.isNotEmpty ?? false;

  void _noteDesktopVersion(String v) {
    if (v == desktopVersion) return;
    unawaited(desktopStore.saveDesktopVersion(v));
    notifyListeners();
  }

  // ---- the desktop's global settings, cached on the phone -------------
  //
  // Auto-rewind, the skip intervals and "start at the first chapter" are the
  // desktop's settings. The phone keeps a copy so they apply offline, and
  // they can be changed offline too: the change is saved here at once and
  // marked pending, then sent to the desktop when it is next in reach
  // ([syncSettings]), before the desktop's values are read back. A change
  // made on the phone while offline wins over one made on the desktop.

  /// Auto-rewind on resume.
  bool get autoRewind => desktopStore.autoRewind;

  /// "Shake to extend" the sleep timer: a phone-only setting, kept in the
  /// local prefs only.
  bool get shakeToExtend => desktopStore.shakeToExtend;
  Future<void> setShakeToExtend(bool v) async {
    await desktopStore.saveShakeToExtend(v);
    notifyListeners();
  }

  /// Skip back / forward seconds. The player buttons, notification, lock
  /// screen and Bluetooth all read these live.
  int get skipBackS => desktopStore.skipBackS;
  int get skipForwardS => desktopStore.skipForwardS;

  /// "Start books at the first chapter" (where a book never opened begins;
  /// the desktop applies it).
  bool get startAtBody => desktopStore.startAtBody;

  /// The languages being learned (#325), chosen on the desktop.
  List<String> get languagesLearning => desktopStore.languagesLearning;

  /// The language of [doc] while learning is on for it.
  String? learningLanguage(DocSummary? doc) =>
      doc != null && doc.learning ? primaryLanguage(doc.language) : null;

  /// Setting changes not yet on the desktop (api names, e.g. 'auto_rewind').
  Set<String> get pendingSettings => desktopStore.pendingSettings;

  Future<void> setAutoRewind(bool v) async {
    await desktopStore.saveAutoRewind(v);
    await _changed('auto_rewind');
  }

  Future<void> setSkipBackS(int v) async {
    await desktopStore.saveSkipBackS(v);
    await _changed('skip_back_s');
  }

  Future<void> setSkipForwardS(int v) async {
    await desktopStore.saveSkipForwardS(v);
    await _changed('skip_forward_s');
  }

  Future<void> setStartAtBody(bool v) async {
    await desktopStore.saveStartAtBody(v);
    await _changed('start_at_body');
  }

  /// A setting was changed here: mark it pending and send it now if the
  /// desktop is in reach (it stays pending if that fails).
  Future<void> _changed(String key) async {
    await desktopStore.savePendingSettings({...pendingSettings, key});
    notifyListeners();
    if (isConnected) await _pushSettings();
  }

  Object _localSetting(String key) => switch (key) {
    'auto_rewind' => autoRewind,
    'skip_back_s' => skipBackS,
    'skip_forward_s' => skipForwardS,
    'start_at_body' => startAtBody,
    _ => throw ArgumentError(key),
  };

  /// Sends the pending changes; true when there are none left.
  Future<bool> _pushSettings() async {
    final a = api;
    final keys = pendingSettings;
    if (keys.isEmpty) return true;
    if (a == null) return false;
    try {
      await a.putSettings({for (final k in keys) k: _localSetting(k)});
    } catch (_) {
      return false; // offline again: still pending
    }
    // Changed again meanwhile? Then that change is still to be sent.
    final now = pendingSettings;
    await desktopStore.savePendingSettings({
      for (final k in now)
        if (!keys.contains(k)) k,
    });
    notifyListeners();
    return true;
  }

  /// On (re)connect: sends what was changed here, then reads the desktop's
  /// values into the cache (only those with no change of ours pending).
  Future<void> syncSettings() async {
    if (!await _pushSettings()) return;
    final a = api;
    if (a == null) return;
    final Map<String, dynamic> j;
    try {
      j = await a.getSettings();
    } catch (_) {
      return; // offline or an older desktop: keep the cached values
    }
    final pending = pendingSettings;
    var changed = false;
    Future<void> take<T>(
      String key,
      T? v,
      T current,
      Future<void> Function(T) save,
    ) async {
      if (v == null || pending.contains(key) || v == current) return;
      await save(v);
      changed = true;
    }

    await take<bool>(
      'auto_rewind',
      j['auto_rewind'] as bool?,
      autoRewind,
      desktopStore.saveAutoRewind,
    );
    await take<int>(
      'skip_back_s',
      (j['skip_back_s'] as num?)?.toInt(),
      skipBackS,
      desktopStore.saveSkipBackS,
    );
    await take<int>(
      'skip_forward_s',
      (j['skip_forward_s'] as num?)?.toInt(),
      skipForwardS,
      desktopStore.saveSkipForwardS,
    );
    await take<bool>(
      'start_at_body',
      j['start_at_body'] as bool?,
      startAtBody,
      desktopStore.saveStartAtBody,
    );
    final learning = (j['languages_learning'] as List?)
        ?.whereType<String>()
        .toList();
    if (learning != null && !listEquals(learning, languagesLearning)) {
      await desktopStore.saveLanguagesLearning(learning);
      changed = true;
    }
    if (changed) notifyListeners();
  }

  /// The port currently bound (the pairing pool's, while pairing).
  int? get listenPort => (_pairPool ?? pool)?.port;
  bool get isListening => pool?.isListening ?? false;

  /// Starts listening for lifecycle changes (not done in tests).
  void attachLifecycle() {
    WidgetsBinding.instance.addObserver(this);
    _observing = true;
  }

  bool _observing = false;

  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    if (state == AppLifecycleState.resumed) {
      setForeground(true);
      bumpLibrary(); // refresh reading progress
    } else if (state == AppLifecycleState.paused ||
        state == AppLifecycleState.hidden) {
      setForeground(false);
    }
  }

  void setForeground(bool v) {
    if (_foreground == v) return;
    _foreground = v;
    // A platform network event may have been missed while backgrounded.
    if (v) unawaited(_refreshNetwork());
    unawaited(
      _syncListening().then((_) {
        // Back on screen and not connected: poll for the desktop again.
        if (v && !_disposed && isPaired && !isConnected && !_pairing) {
          _startHelloTimer();
          if ((pool?.idleCount ?? 0) > 0) unawaited(_tryHello());
        }
      }),
    );
  }

  /// Keeps the pool listening while a transfer runs in the background.
  /// Returns the matching release. Ref-counted.
  void Function() holdListening() {
    _holds++;
    unawaited(_syncListening());
    var released = false;
    return () {
      if (released) return;
      released = true;
      _holds--;
      unawaited(_syncListening());
    };
  }

  bool _storedLoaded = false;

  /// Reads the pairing from storage. main() awaits this before the first
  /// frame so a paired phone never flashes the pair screen (which would start
  /// the camera and ask for its permission).
  Future<void> loadStored() async {
    if (_storedLoaded) return;
    desktop = desktopStore.load();
    credentials = await credentialStore.load();
    _storedLoaded = true;
  }

  Future<void> init() async {
    await loadStored();
    await _startNetworkWatch();
    if (!isPaired) {
      desktop = null;
      status = ConnStatus.unpaired;
      notifyListeners();
      return;
    }
    status = ConnStatus.connecting;
    _bind();
    notifyListeners();
    await _syncListening();
  }

  // ---- fast loss detection ----

  Future<void> _startNetworkWatch() async {
    final n = network;
    if (n == null || _netSub != null) return;
    _netSub = n.changes.listen(_onNetwork);
    _livenessTimer ??= Timer.periodic(livenessInterval, (_) => _liveness());
    _onNetwork(await n.current());
  }

  /// Re-reads the platform's network state, so a missed event (e.g. Android
  /// lifting a background network block) can't leave `networkUp` stale.
  Future<void> _refreshNetwork() async {
    final n = network;
    if (n == null || _disposed || _netSub == null) return;
    try {
      _onNetwork(await n.current());
    } catch (_) {}
  }

  /// No Wi-Fi/LAN means disconnected right now; it coming back means the
  /// desktop's redial (and our hello) is worth trying immediately.
  void _onNetwork(bool up) {
    if (_disposed || networkUp == up) return;
    networkUp = up;
    if (!up) {
      _lostTimer?.cancel();
      pool?.clearHello();
      pool?.purgeIdle();
      if (status == ConnStatus.connected) {
        status = ConnStatus.searching;
        notifyListeners();
      }
      // Keeps ticking while offline: each tick re-checks the network.
      if (isPaired && status != ConnStatus.revoked && pool != null) {
        _startHelloTimer();
      }
    } else if (isPaired && status != ConnStatus.revoked) {
      if (status != ConnStatus.connected) _startHelloTimer();
      pool?.poke();
      if ((pool?.idleCount ?? 0) > 0) unawaited(_tryHello());
    }
  }

  /// Short hello over the pooled link while connected: a link that went
  /// silent (no RST, e.g. Wi-Fi dropped) is found in seconds, not minutes.
  Future<void> _liveness() async {
    final a = api;
    if (a == null ||
        status != ConnStatus.connected ||
        !_foreground ||
        _pairing ||
        _helloInFlight ||
        _livenessInFlight) {
      return;
    }
    _livenessInFlight = true;
    try {
      final h = await a.hello(timeout: livenessTimeout);
      // The desktop may have been updated and restarted between two checks.
      if (identical(api, a)) _noteDesktopVersion(h.appVersion);
    } on ApiException catch (e) {
      if (identical(api, a)) noteTransportError(e);
    } catch (e) {
      if (identical(api, a) &&
          status == ConnStatus.connected &&
          !_justBusy(e)) {
        pool?.purgeIdle();
        noteTransportError(e);
      }
    } finally {
      _livenessInFlight = false;
    }
  }

  void bumpLibrary() {
    libraryVersion++;
    notifyListeners();
  }

  // ---- pool lifecycle ----

  /// Builds the pool + api for the current desktop/credentials.
  void _bind() {
    final r = desktop!, c = credentials!;
    _unbind();
    final p = ReversePool(
      fingerprint: r.fp,
      ports: ports,
      addresses: r.addresses,
    );
    pool = p;
    api = KotobaApi(pool: p, credentials: c);
    _watch(p);
  }

  void _watch(ReversePool p) {
    _arrivalSub = p.arrivals.listen((_) {
      if (status != ConnStatus.connected) unawaited(_tryHello());
    });
    _connSub = p.connectedChanges.listen(_onPoolConnected);
    _lostSub = p.listenerLost.listen((_) {
      if (identical(pool, p)) {
        _setStatus(ConnStatus.searching);
        _scheduleListenRetry();
      }
    });
  }

  /// Re-runs [_syncListening] after a doubling delay while a listener is
  /// wanted but not up (failed bind, socket killed by the OS).
  void _scheduleListenRetry() {
    if (_disposed || _listenRetry != null) return;
    final d = _listenBackoff == null
        ? listenRetryMin
        : Duration(
            milliseconds: (_listenBackoff!.inMilliseconds * 2).clamp(
              listenRetryMin.inMilliseconds,
              listenRetryMax.inMilliseconds,
            ),
          );
    _listenBackoff = d;
    _listenRetry = Timer(d, () {
      _listenRetry = null;
      unawaited(_syncListening());
    });
  }

  /// Delay before the next listener retry (null: none scheduled yet). Tests.
  Duration? get listenBackoff => _listenBackoff;

  void _unbind() {
    _helloTimer?.cancel();
    _lostTimer?.cancel();
    _arrivalSub?.cancel();
    _connSub?.cancel();
    _lostSub?.cancel();
    _listenRetry?.cancel();
    _listenRetry = null;
    _listenBackoff = null;
    _helloTimer = _lostTimer = null;
    _arrivalSub = _connSub = _lostSub = null;
    final old = api;
    api = null;
    // Let transfers still running finish before the client closes.
    old?.close(force: false);
    final p = pool;
    pool = null;
    if (p != null) unawaited(p.close());
  }

  bool get _wantListening =>
      !_pairing &&
      isPaired &&
      status != ConnStatus.revoked &&
      (_foreground || _holds > 0);

  Future<void> _syncListening() async {
    if (_disposed || _pairing) return;
    final p = pool;
    if (p == null) return;
    if (_wantListening) {
      if (p.isListening) {
        _listenBackoff = null;
        return;
      }
      try {
        await p.start();
        listenError = null;
        _listenBackoff = null;
        _listenRetry?.cancel();
        _listenRetry = null;
      } on SocketException {
        listenError =
            'Could not listen on ports ${ports.join(', ')}: another app is using them.';
        _setStatus(ConnStatus.searching);
        _scheduleListenRetry();
        return;
      } on StateError {
        return;
      }
      if (status != ConnStatus.connected) {
        _setStatus(ConnStatus.searching);
        _startHelloTimer();
      }
    } else if (p.isListening) {
      _listenRetry?.cancel();
      _listenRetry = null;
      _helloTimer?.cancel();
      _helloTimer = null;
      _lostTimer?.cancel();
      await p.stop();
      if (status == ConnStatus.connected) _setStatus(ConnStatus.searching);
    }
  }

  void _setStatus(ConnStatus s) {
    if (status == s && listenError == null) {
      return;
    }
    status = s;
    notifyListeners();
  }

  /// In the background (a download or a loaded book keeps the link up)
  /// the desktop is looked for this often instead of every [helloRetry]:
  /// each try wakes the radio.
  static const backgroundHelloEvery = Duration(seconds: 30);
  DateTime _helloTriedAt = DateTime.fromMillisecondsSinceEpoch(0);

  void _startHelloTimer() {
    _helloTimer ??= Timer.periodic(helloRetry, (_) {
      if (!_foreground &&
          DateTime.now().difference(_helloTriedAt) < backgroundHelloEvery) {
        return;
      }
      _helloTriedAt = DateTime.now();
      if (!networkUp) unawaited(_refreshNetwork());
      if (status == ConnStatus.connected || !(pool?.isListening ?? false)) {
        return;
      }
      if (pool!.idleCount > 0) {
        unawaited(_tryHello());
      } else if (_foreground &&
          DateTime.now().difference(_lookedAt) > lookEvery) {
        unawaited(_lookForServer());
      }
    });
  }

  /// How often a server that doesn't answer where it was is looked for.
  static const lookEvery = Duration(seconds: 15);
  DateTime _lookedAt = DateTime.fromMillisecondsSinceEpoch(0);

  /// The server may have another address now (the router hands them out).
  /// It is recognised by its certificate.
  Future<void> _lookForServer() async {
    final rec = desktop;
    if (rec == null || !rec.isServer) return;
    _lookedAt = DateTime.now();
    final finder = makeFinder();
    try {
      final found = finder.changes
          .map((_) => finder.servers.where((s) => s.fp == rec.fp).firstOrNull)
          .firstWhere((s) => s != null)
          .timeout(const Duration(seconds: 6));
      found.ignore();
      await finder.start();
      final at = (await found)!.address;
      final p = pool;
      if (!identical(desktop, rec) || p == null || p.addresses.first == at) {
        return;
      }
      desktop = rec.reachedAt(at);
      await desktopStore.save(desktop!);
      p.addresses
        ..clear()
        ..addAll(desktop!.addresses);
      p.poke();
    } catch (_) {
      // Not on this network.
    } finally {
      await finder.close();
    }
  }

  /// Says hello over a pooled socket; connected on success, revoked on 401.
  Future<void> _tryHello() async {
    final a = api, p = pool, rec = desktop;
    if (a == null || p == null || rec == null || _helloInFlight || _pairing) {
      return;
    }
    if (status == ConnStatus.revoked || !networkUp) return;
    _helloInFlight = true;
    try {
      final h = await a.hello(timeout: const Duration(seconds: 8));
      if (!identical(api, a)) return; // re-bound meanwhile
      if (h.desktopId != rec.id) {
        return; // not our desktop (can't happen when pinned)
      }
      p.noteHello();
      _lostTimer?.cancel();
      _noteDesktopVersion(h.appVersion);
      if (status != ConnStatus.connected) {
        listenError = null;
        status = ConnStatus.connected;
        a.dropStalled(const Duration(seconds: 2));
        notifyListeners();
        unawaited(syncSettings());
      }
    } on ApiException catch (e) {
      if (e.unauthorized) {
        // The desktop answered but no longer knows this phone.
        status = ConnStatus.revoked;
        p.clearHello();
        notifyListeners();
        unawaited(_syncListening());
      }
    } catch (_) {
      // Dead pooled socket / timeout: the next arrival or tick retries.
    } finally {
      _helloInFlight = false;
    }
  }

  void _onPoolConnected(bool connected) {
    if (connected) {
      _lostTimer?.cancel();
      return;
    }
    if (status != ConnStatus.connected) return;
    _lostTimer?.cancel();
    _lostTimer = Timer(lostGrace, () {
      if (pool?.isConnected ?? false) return;
      if (status == ConnStatus.connected) _setStatus(ConnStatus.searching);
      _startHelloTimer();
    });
  }

  /// "Try again now": (re)start listening, say hello, and wait a few seconds
  /// for the desktop to show up.
  Future<void> reconnect({Duration wait = const Duration(seconds: 4)}) async {
    if (!isPaired || _pairing) return;
    if (status == ConnStatus.revoked) return;
    if (pool == null) _bind();
    await _syncListening();
    if (isConnected) return;
    final p = pool;
    if (p == null || !p.isListening) return;
    p.poke();
    unawaited(_lookForServer());
    try {
      await p.whenAvailable(wait);
    } on SocketException {
      return;
    }
    await _tryHello();
  }

  // ---- pairing ----

  /// Pairs using a scanned/pasted v2 URI: listens pinned to the QR's
  /// fingerprint, waits (up to [pairingWait]) for the desktop to dial in, then
  /// `POST /phone/v1/pair`. Throws [ApiException] on a refused code,
  /// [TimeoutException] when the desktop never showed up, [StateError] when
  /// nothing can listen, [PairCancelled] if [cancelPairing] was called.
  Future<void> pair(PairUri uri) => _pairWith(
    fp: uri.fp,
    wait: pairingWait,
    notFound:
        'Could not find ${uri.name}. Keep Kotoba open on your computer, on the same Wi-Fi, and try again.',
    ask: (a, replaces) => a.pair(uri.code, deviceName, replaces: replaces),
  );

  /// Signs in on an always-on server, pinned to the certificate it answered
  /// with. Throws like [pair]; the [ApiException] is a 401 for a wrong
  /// password, 429 after too many, 409 when the server has none yet.
  Future<void> signIn(ServerInfo server, String password) => _pairWith(
    fp: server.fp,
    address: server.address,
    wait: const Duration(seconds: 10),
    notFound: 'Could not reach ${server.name}. Try again.',
    ask: (a, replaces) => a.signIn(password, deviceName, replaces: replaces),
  );

  /// The computer it was paired with is told, when it is in reach, so that it
  /// doesn't keep a phone that is gone.
  Future<void> _pairWith({
    required String fp,
    ServerAddress? address,
    required Duration wait,
    required String notFound,
    required Future<PairResult> Function(KotobaApi a, Credentials? replaces)
    ask,
  }) async {
    final prevDesktop = desktop, prevCreds = credentials;
    // By certificate: anyone can claim an id, and this gets our secret.
    final again = prevDesktop?.fp == fp;
    final leaving = isConnected && !again && pool != null
        ? (api: api!, pool: pool!)
        : null;
    if (leaving != null) {
      api = null;
      pool = null; // _unbind would close them
    }
    _pairing = true;
    _pairAbort = Completer<void>();
    _unbind();
    status = ConnStatus.connecting;
    notifyListeners();
    final p = ReversePool(fingerprint: fp, ports: ports, addresses: [?address]);
    final a = KotobaApi(pool: p);
    _pairPool = p;
    var adopted = false;
    try {
      await leaving?.pool.stopAccepting(); // the same port
      try {
        await p.start();
      } on SocketException {
        throw StateError(
          'Could not listen for the desktop on ports ${ports.join(', ')} '
          '(another app is using them).',
        );
      }
      listenError = null;
      final arrived = p.whenAvailable(wait);
      final abort = _pairAbort!.future.then<void>((_) => throw PairCancelled());
      try {
        await Future.any([arrived, abort]);
      } on SocketException {
        throw TimeoutException(notFound);
      }
      final r = await Future.any([
        ask(a, again ? prevCreds : null).timeout(const Duration(seconds: 15)),
        abort.then<PairResult>((_) => throw PairCancelled()),
      ]);
      final cred = Credentials(r.deviceId, r.deviceSecret);
      if (prevDesktop != null && prevDesktop.id != r.desktopId) {
        await onPairingReset?.call();
      }
      await credentialStore.save(cred);
      credentials = cred;
      desktop = DesktopRecord(
        id: r.desktopId,
        name: r.desktopName,
        fp: fp,
        // Also where it was before: at home, or over a VPN.
        addresses: again && address != null ? prevDesktop!.addresses : const [],
      );
      if (address != null) {
        desktop = desktop!.reachedAt(address);
        for (final x in desktop!.addresses.skip(1)) {
          p.addresses.add(x);
        }
      }
      await desktopStore.save(desktop!);
      await desktopStore.saveDesktopVersion(r.appVersion);
      // Adopt the pairing pool: its sockets are already open.
      pool = p;
      // The pairing client kept its socket for keep-alive; let it go, or
      // it holds one of the desktop's 8 sockets for this phone unused.
      a.close();
      api = KotobaApi(pool: p, credentials: cred);
      _watch(p);
      p.noteHello();
      adopted = true;
      status = ConnStatus.connected;
      _pairing = false;
      notifyListeners();
      unawaited(_syncListening());
      unawaited(syncSettings());
    } catch (_) {
      _pairing = false;
      if (!adopted) {
        a.close();
        await p.close();
        desktop = prevDesktop;
        credentials = prevCreds;
        if (isPaired) {
          status = ConnStatus.searching;
          _bind();
        } else {
          status = ConnStatus.unpaired;
        }
        notifyListeners();
        unawaited(_syncListening());
      }
      rethrow;
    } finally {
      _pairAbort = null;
      _pairPool = null;
      _pairing = false;
      if (leaving != null) {
        unawaited(_leave(leaving.api, leaving.pool, tell: adopted));
      }
    }
  }

  /// Lets go of the computer this phone was paired with.
  Future<void> _leave(KotobaApi a, ReversePool p, {required bool tell}) async {
    if (tell) {
      try {
        await a.unpairThisPhone();
      } catch (_) {} // out of reach
    }
    a.close();
    await p.close();
  }

  void cancelPairing() {
    final c = _pairAbort;
    if (c != null && !c.isCompleted) c.complete();
  }

  // ---- failures ----

  /// Whether [e] is a request that timed out while a transfer was moving:
  /// the link is full, not gone. Taking it for gone stopped every download,
  /// which then all started again.
  bool _justBusy(Object e) =>
      e is TimeoutException &&
      (api?.movedWithin(const Duration(seconds: 3)) ?? false);

  /// A request failed: a 401 means this phone was removed; any other
  /// transport error means the desktop probably went away.
  void noteTransportError(Object e) {
    if (e is ApiException) {
      if (e.unauthorized &&
          (status == ConnStatus.connected || status == ConnStatus.connecting)) {
        status = ConnStatus.revoked;
        pool?.clearHello();
        notifyListeners();
        unawaited(_syncListening());
      }
      return;
    }
    if (e is TransferCancelled || _justBusy(e)) return;
    if (status == ConnStatus.connected) {
      pool?.clearHello();
      status = ConnStatus.searching;
      notifyListeners();
      _startHelloTimer();
      if ((pool?.idleCount ?? 0) > 0) unawaited(_tryHello());
    }
  }

  /// Tells the computer when it is in reach; an older desktop doesn't know
  /// the request.
  Future<void> forget() async {
    cancelPairing();
    if (isConnected) {
      try {
        await api!.unpairThisPhone();
      } catch (_) {}
    }
    _unbind();
    desktop = null;
    credentials = null;
    listenError = null;
    status = ConnStatus.unpaired;
    await desktopStore.clear();
    await credentialStore.clear();
    await onPairingReset?.call();
    notifyListeners();
  }

  @override
  void dispose() {
    _disposed = true;
    _livenessTimer?.cancel();
    _netSub?.cancel();
    if (_observing) WidgetsBinding.instance.removeObserver(this);
    _unbind();
    super.dispose();
  }
}

class PairCancelled implements Exception {
  @override
  String toString() => 'Pairing cancelled';
}
