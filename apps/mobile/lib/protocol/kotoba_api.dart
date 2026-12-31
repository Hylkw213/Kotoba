import 'dart:async';
import 'dart:convert';
import 'dart:io';
import 'dart:math';
import 'dart:typed_data';

import '../connect/sse_parser.dart';
import 'book_text.dart';
import 'bundle.dart';
import 'bookmark.dart';
import 'learning.dart';
import 'listening_session.dart';
import 'models.dart';
import 'reverse_pool.dart';
import 'text_models.dart';

typedef ProgressCallback = void Function(int done, int? total);

/// This start of the app. The desktop orders places by the phone's clock only
/// within one: a restart forgets how far `phoneNow` was.
final _started = '${DateTime.now().microsecondsSinceEpoch}-$pid';

/// How far the desktop's clock is ahead: [known], moved no further than an
/// answer stamped [desktop], asked for at [sent] and here at [came], proves. It
/// was written somewhere in between: one held up on the way says little.
Duration clockAhead(
  Duration known,
  DateTime desktop,
  DateTime sent,
  DateTime came,
) {
  final least = desktop.difference(came);
  // The stamp leaves out the part of a second.
  final most = desktop.difference(sent) + const Duration(seconds: 1);
  if (known < least || most < least) return least;
  return known > most ? most : known;
}

/// HTTP client for the desktop's phone listener (wire contract v1 + v2
/// transport). The desktop dials the phone, so there is no host or port: every
/// request takes an already-TLS-secured, fingerprint-pinned socket from the
/// [ReversePool] (see [ReversePool.createHttpClient]) and speaks plain
/// `http://kotoba-desktop/...` over it. Not final so tests can subclass it
/// (a subclass with no pool must override every method it calls).
class KotobaApi {
  KotobaApi({this.pool, this.credentials, HttpClient? client})
    : _client = client; // ignore: prefer_initializing_formals

  final ReversePool? pool;
  final Credentials? credentials;
  HttpClient? _client;

  static const _base = 'http://kotoba-desktop';

  /// When bytes of a transfer last came in (or went out).
  DateTime? _movedAt;
  void _moved() => _movedAt = DateTime.now();

  final _reads = <_Read>{};

  /// Ends the transfers that got nothing for [idle] (as [TransferStalled]).
  /// After the link was gone for a while, a socket from before can stay
  /// silent for as long again, while a new one works at once: called when
  /// the desktop answers on a new one.
  void dropStalled(Duration idle) {
    final now = DateTime.now();
    for (final t in _reads.toList()) {
      if (now.difference(t.at) >= idle) t.stop();
    }
  }

  /// The body of [res], chunk by chunk.
  _Read _body(HttpClientResponse res, Duration stall) =>
      _Read(this, StreamIterator(res), stall);

  /// Whether a transfer moved within [d]: then the desktop is there,
  /// however long another request has to wait on the busy link.
  bool movedWithin(Duration d) {
    final at = _movedAt;
    return at != null && DateTime.now().difference(at) < d;
  }

  HttpClient get _http {
    final c = _client;
    if (c != null) return c;
    final p = pool;
    if (p == null) throw StateError('KotobaApi has no pool');
    return _client = p.createHttpClient();
  }

  /// A one-connection client of its own for the liveness [hello]: on the
  /// shared one it waited in line behind a busy download's requests, timed
  /// out, and the app took the desktop for gone, which restarted every
  /// download, over and over (6 + 1 stays within the desktop's 8 sockets
  /// per phone, with one to spare for `synthesis/all`).
  HttpClient? _controlClient;
  HttpClient get _control {
    if (_client != null && pool == null) return _client!; // tests
    final c = _controlClient;
    if (c != null) return c;
    final p = pool;
    if (p == null) throw StateError('KotobaApi has no pool');
    return _controlClient = p.createHttpClient(maxConnections: 1, first: true);
  }

  /// The next [hello] gets a client of its own. An aborted request on a
  /// connection that died with the Wi-Fi doesn't always give its place in
  /// the client back, and with one connection every later hello then waited
  /// behind it: the app kept looking for a desktop that was there.
  void freshControl() {
    if (_controlClient == null) return;
    _controlClient!.close(force: true);
    _controlClient = null;
  }

  /// The same for the other requests, called once the desktop is back: new
  /// ones start on a new client; those still running end by themselves.
  void freshClient() {
    if (pool == null) return; // tests bring their own
    _client?.close();
    _client = null;
  }

  /// With `force: false` requests already in flight run to completion
  /// before the client shuts down; a later request builds a fresh client.
  void close({bool force = true}) {
    _client?.close(force: force);
    _client = null;
    _controlClient?.close(force: force);
    _controlClient = null;
  }

  Uri _uri(String path, [Map<String, String>? query]) =>
      Uri.parse('$_base$path').replace(queryParameters: query);

  static bool _isIo(Object e) =>
      e is SocketException ||
      e is HttpException ||
      e is TlsException ||
      e is IOException;

  /// Sends a request. A pooled socket the desktop closed while it sat idle
  /// only shows up as an I/O error on first use, so idempotent requests
  /// ([retry]) are re-sent on a fresh socket (up to three times). A function
  /// as [jsonBody] is asked each time, once there is a socket.
  Future<HttpClientResponse> _send(
    String method,
    String path, {
    Object? jsonBody,
    Map<String, String>? headers,
    Map<String, String>? query,
    Duration? timeout,
    CancelToken? cancel,
    bool auth = true,
    bool? retry,
    bool control = false,
  }) async {
    final canRetry = retry ?? (method == 'GET' || method == 'PUT');
    HttpClientRequest? req;
    // Set once the caller stopped waiting (timeout): the abandoned attempt
    // must not retry on a fresh socket nor keep a request alive.
    var abandoned = false;
    Future<HttpClientResponse> attempt() async {
      req = await (control ? _control : _http).openUrl(
        method,
        _uri(path, query),
      );
      if (cancel?.isCancelled ?? false) {
        req!.abort();
        throw TransferCancelled();
      }
      if (auth && credentials != null) {
        req!.headers.set(
          HttpHeaders.authorizationHeader,
          'Bearer ${credentials!.bearer}',
        );
      }
      headers?.forEach(req!.headers.set);
      final body = jsonBody is Object? Function() ? jsonBody() : jsonBody;
      if (body != null) {
        final bytes = utf8.encode(jsonEncode(body));
        req!.headers.contentType = ContentType.json;
        req!.contentLength = bytes.length;
        req!.add(bytes);
      } else if (method != 'GET' && method != 'HEAD') {
        req!.contentLength = 0; // not an empty chunked body
      }
      final sent = DateTime.now();
      final res = await req!.close();
      _noteClock(res.headers.date, sent);
      return res;
    }

    Future<HttpClientResponse> go() async {
      for (var n = 0; ; n++) {
        try {
          return await attempt();
        } catch (e) {
          if (_isIo(e)) pool?.purgeIdle();
          if (!canRetry ||
              abandoned ||
              n >= 3 ||
              !_isIo(e) ||
              (cancel?.isCancelled ?? false)) {
            rethrow;
          }
        }
      }
    }

    if (timeout == null && cancel == null) return go();
    final off = cancel?.listen(() => req?.abort(TransferCancelled()));
    try {
      final f = go();
      // If the timeout wins, `f` is abandoned and may still fail later
      // (the pool giving up on its connect); nobody awaits it then.
      f.ignore();
      return await (timeout == null
          ? f
          : f.timeout(
              timeout,
              onTimeout: () {
                abandoned = true;
                req?.abort();
                if (control) freshControl();
                throw TimeoutException('Desktop did not answer', timeout);
              },
            ));
    } finally {
      off?.call();
    }
  }

  /// How far the desktop's clock is ahead of this phone's, by the `Date` of
  /// its answers.
  Duration _clockAhead = Duration.zero;

  void _noteClock(DateTime? desktop, DateTime sent) {
    if (desktop == null) return;
    _clockAhead = clockAhead(_clockAhead, desktop, sent, DateTime.now());
  }

  /// A book from the desktop, with `last_active_at` by this phone's clock:
  /// it is compared with when this phone saved its own place, and with a
  /// phone that is minutes off the older of the two would win.
  DocSummary _doc(Map<String, dynamic> j) {
    final at = DateTime.tryParse(j['last_active_at'] as String? ?? '');
    if (at == null ||
        !at.isUtc ||
        _clockAhead.abs() < const Duration(seconds: 5)) {
      return DocSummary.fromJson(j);
    }
    return DocSummary.fromJson({
      ...j,
      'last_active_at': at.subtract(_clockAhead).toIso8601String(),
    });
  }

  /// Asks the desktop for a compressed answer, where it has one (a book's
  /// text, #354). Not `accept-encoding`: HttpClient sends that by itself,
  /// also from the apps that couldn't unpack the answer, so the desktop
  /// can't go by it. An older desktop doesn't know this one.
  static const _acceptGzip = {'x-kotoba-accept-encoding': 'gzip'};

  Future<String> _readBody(HttpClientResponse res, {Duration? idle}) {
    final packed =
        res.headers.value(HttpHeaders.contentEncodingHeader) == 'gzip';
    final Stream<List<int>> bytes = packed ? res.transform(gzip.decoder) : res;
    final f = bytes.transform(utf8.decoder).join();
    return idle == null ? f : f.timeout(idle);
  }

  Future<dynamic> _json(
    String method,
    String path, {
    Object? jsonBody,
    Duration? timeout,
    bool auth = true,
    bool? retry,
    Map<String, String>? query,
    Set<int> ok = const {200, 201, 202, 204},
    bool control = false,
    CancelToken? cancel,
  }) async {
    final res = await _send(
      method,
      path,
      cancel: cancel,
      jsonBody: jsonBody,
      headers: method == 'GET' ? _acceptGzip : null,
      timeout: timeout,
      auth: auth,
      retry: retry,
      query: query,
      control: control,
    );
    final body = timeout == null
        ? await _readBody(res)
        : await _readBody(res).timeout(timeout);
    if (!ok.contains(res.statusCode)) throw ApiException(res.statusCode, body);
    return body.isEmpty ? null : jsonDecode(body);
  }

  // --- listener-owned ---

  Future<PairResult> pair(String code, String deviceName) async {
    final j = await _json(
      'POST',
      '/phone/v1/pair',
      jsonBody: {'code': code, 'device_name': deviceName},
      auth: false,
    );
    return PairResult.fromJson(j as Map<String, dynamic>);
  }

  /// [fresh]: this phone lost the desktop and starts over. The desktop then
  /// closes the sockets from before, which it can't see are dead and which
  /// keep it from dialing new ones (it has at most 8 per phone).
  Future<Hello> hello({Duration? timeout, bool fresh = false}) async {
    final j = await _json(
      'GET',
      '/phone/v1/hello',
      query: {'fresh': fresh ? '1' : '0'},
      timeout: timeout,
      control: true,
    );
    return Hello.fromJson(j as Map<String, dynamic>);
  }

  /// Long-polls `GET /phone/v1/inbox?wait=N`: files the desktop wants to send.
  /// Returns `[]` after the desktop's wait elapses.
  Future<List<InboxItem>> inbox({int wait = 25, CancelToken? cancel}) async {
    final res = await _send(
      'GET',
      '/phone/v1/inbox',
      query: {'wait': '$wait'},
      timeout: Duration(seconds: wait + 15),
      cancel: cancel,
    );
    final body = await _readBody(res, idle: Duration(seconds: wait + 15));
    if (res.statusCode != 200) throw ApiException(res.statusCode, body);
    final j = jsonDecode(body) as Map<String, dynamic>;
    return [
      for (final i in (j['items'] as List? ?? const []))
        InboxItem.fromJson(i as Map<String, dynamic>),
    ];
  }

  Future<void> ackInbox(List<String> ids) async {
    await _json(
      'POST',
      '/phone/v1/inbox/ack',
      jsonBody: {'ids': ids},
      retry: true,
      timeout: const Duration(seconds: 20),
    );
  }

  // --- proxied api ---

  Future<List<DocSummary>> listDocs() async {
    final j = await _json('GET', '/api/docs') as List;
    return [for (final d in j) _doc(d as Map<String, dynamic>)];
  }

  /// The desktop's collections, in its order (read-only on the phone).
  Future<List<PhoneCollection>> listCollections() async {
    final j = await _json('GET', '/api/collections') as List;
    return [
      for (final c in j) PhoneCollection.fromJson(c as Map<String, dynamic>),
    ];
  }

  /// Asks the desktop to synthesize the whole book in the background
  /// (`POST .../synthesis/all`). The response's `added` (whether this call
  /// put the book in the queue); null when the desktop doesn't say. Throws
  /// [ApiException] 404 on a desktop without the route. Goes through the
  /// shared client: a client of its own needed a socket beyond the ones
  /// the shared client keeps, and with many books starting at once there
  /// was none (the desktop gives a phone 8), so each one waited 10 s and
  /// failed, and the app took the desktop for gone.
  Future<bool?> synthesizeAll(String docId) async {
    final j = await _json(
      'POST',
      '/api/docs/$docId/synthesis/all',
      timeout: const Duration(seconds: 20),
    );
    return j is Map && j['added'] is bool ? j['added'] as bool : null;
  }

  /// Undoes the whole-book request a download made: takes the book out of
  /// the computer's queue (the phone deleted its download). A 404/405 from
  /// an older desktop is an [ApiException] the caller may ignore.
  Future<void> stopSynthesizeAll(String docId) async {
    await _json(
      'DELETE',
      '/api/docs/$docId/synthesis/all',
      timeout: const Duration(seconds: 15),
    );
  }

  // --- the Library's book menu (the desktop card's ⋯ menu) ---

  /// "Mark as finished" / "Mark as unfinished".
  Future<DocSummary> setFinished(String docId, bool finished) async => _doc(
    await _json(
          'PATCH',
          '/api/docs/$docId/settings',
          jsonBody: {'finished': finished},
          retry: true,
          timeout: const Duration(seconds: 20),
        )
        as Map<String, dynamic>,
  );

  /// "Edit details": only the fields given are sent; an empty author or
  /// series (or a null [seriesIndex] in [update]) clears it on the computer.
  Future<DocSummary> updateDetails(
    String docId,
    Map<String, Object?> update,
  ) async => _doc(
    await _json(
          'PATCH',
          '/api/docs/$docId/details',
          jsonBody: update,
          retry: true,
          timeout: const Duration(seconds: 20),
        )
        as Map<String, dynamic>,
  );

  /// "Re-extract text": the computer reads the book's file again (409 while
  /// it already is).
  Future<void> reextract(String docId) async {
    await _json(
      'POST',
      '/api/docs/$docId/reextract',
      timeout: const Duration(seconds: 20),
    );
  }

  /// "Delete": moves the book to the computer's Trash (restorable there for
  /// 7 days).
  Future<void> deleteDoc(String docId) async {
    await _json(
      'DELETE',
      '/api/docs/$docId',
      retry: true,
      timeout: const Duration(seconds: 20),
    );
  }

  /// Adds books to the computer's preparation queue: at the end ([position]
  /// null; a book already queued keeps its place), or first (0, "Prepare
  /// next").
  Future<DesktopQueue> enqueue(List<String> docIds, {int? position}) async =>
      DesktopQueue.fromJson(
        await _json(
              'POST',
              docIds.length == 1
                  ? '/api/generation/queue'
                  : '/api/generation/queue/batch',
              jsonBody: docIds.length == 1
                  ? {'doc_id': docIds.single, 'position': position}
                  : {'doc_ids': docIds, 'position': position},
              retry: true,
              timeout: const Duration(seconds: 20),
            )
            as Map<String, dynamic>,
      );

  /// "Remove from queue" (and "Remove from Prepared"): the audio made so far
  /// stays on the computer.
  Future<DesktopQueue> dequeue(String docId) async => DesktopQueue.fromJson(
    await _json(
          'DELETE',
          '/api/generation/queue/$docId',
          retry: true,
          timeout: const Duration(seconds: 20),
        )
        as Map<String, dynamic>,
  );

  // --- collections ---

  Future<PhoneCollection> createCollection(String name) async =>
      PhoneCollection.fromJson(
        await _json(
              'POST',
              '/api/collections',
              jsonBody: {'name': name},
              timeout: const Duration(seconds: 20),
            )
            as Map<String, dynamic>,
      );

  Future<PhoneCollection> renameCollection(String id, String name) async =>
      PhoneCollection.fromJson(
        await _json(
              'PATCH',
              '/api/collections/$id',
              jsonBody: {'name': name},
              retry: true,
              timeout: const Duration(seconds: 20),
            )
            as Map<String, dynamic>,
      );

  Future<void> deleteCollection(String id) async {
    await _json(
      'DELETE',
      '/api/collections/$id',
      retry: true,
      timeout: const Duration(seconds: 20),
    );
  }

  /// Puts a book on a collection (idempotent) or takes it off.
  Future<void> setInCollection(String id, String docId, bool inIt) async {
    await _json(
      inIt ? 'PUT' : 'DELETE',
      '/api/collections/$id/items/$docId',
      retry: true,
      timeout: const Duration(seconds: 20),
    );
  }

  /// The desktop's preparation queue (read-only on the phone). Throws
  /// [ApiException] 404 on a desktop too old to share it.
  Future<DesktopQueue> desktopQueue() async => DesktopQueue.fromJson(
    await _json('GET', '/api/generation') as Map<String, dynamic>,
  );

  /// Timed out like every request a download makes: a request on a
  /// connection that died silently would otherwise wait forever, and the
  /// download with it (it starts every round of a phone download).
  Future<DocSummary> getDoc(String id) async => _doc(
    await _json('GET', '/api/docs/$id', timeout: const Duration(seconds: 20))
        as Map<String, dynamic>,
  );

  // --- the Prepare sheet ---

  /// The computer's voice models and their state (read-only on the phone).
  /// Throws [ApiException] 404 on a desktop too old to share them.
  Future<List<VoiceModel>> listModels() async {
    final j = await _json('GET', '/api/models', timeout: kStallTimeout) as List;
    return [for (final m in j) VoiceModel.fromJson(m as Map<String, dynamic>)];
  }

  /// The computer's voice engines with the voices each running one has.
  Future<List<EngineInfo>> listEngines() async {
    final j =
        await _json('GET', '/api/engines', timeout: kStallTimeout) as List;
    return [for (final e in j) EngineInfo.fromJson(e as Map<String, dynamic>)];
  }

  /// Switches the book to [engineId]'s [voiceId] (the only per-book setting
  /// a phone may change). Audio already made in the old voice is made again.
  Future<DocSummary> setVoice(
    String docId,
    String engineId,
    String voiceId,
  ) async => _doc(
    await _json(
          'PATCH',
          '/api/docs/$docId/settings',
          jsonBody: {'engine_id': engineId, 'voice_id': voiceId},
          timeout: const Duration(seconds: 20),
        )
        as Map<String, dynamic>,
  );

  /// A few seconds of [voiceId] speaking (Ogg/Opus): the clip shipped with
  /// Kotoba (read from disk on the computer, quick), else, for a voice with
  /// none (a mix of the user's own) or an older computer, one the engine
  /// makes the first time (slow). Null when there is neither.
  Future<Uint8List?> voiceSample(String engineId, String voiceId) async =>
      await _imageBytes('/phone/v1/voice-samples/$engineId/$voiceId.opus') ??
      await _imageBytes('/api/engines/$engineId/voices/$voiceId/preview.opus');

  /// The desktop's global settings, as its JSON object.
  Future<Map<String, dynamic>> getSettings() async =>
      await _json('GET', '/api/settings') as Map<String, dynamic>;

  /// Changes some of them at once (the others are left alone).
  Future<void> putSettings(Map<String, Object> values) async {
    await _json('PUT', '/api/settings', jsonBody: values);
  }

  /// Cover image bytes, or null when the doc has none (404).
  Future<Uint8List?> cover(String docId) =>
      _imageBytes('/api/docs/$docId/cover');

  /// One of the book's pictures ([name] from [BookImage.name]), or null when
  /// the desktop has no such image (404).
  Future<Uint8List?> docImage(String docId, String name) =>
      _imageBytes('/api/docs/$docId/images/$name');

  Future<Uint8List?> _imageBytes(String path) async {
    final res = await _send('GET', path, timeout: kStallTimeout);
    if (res.statusCode == 404) {
      await res.drain<void>().timeout(kStallTimeout);
      return null;
    }
    if (res.statusCode != 200) {
      throw ApiException(
        res.statusCode,
        await _readBody(res, idle: kStallTimeout),
      );
    }
    final b = BytesBuilder(copy: false);
    await for (final c in res.timeout(kStallTimeout)) {
      b.add(c);
    }
    return b.takeBytes();
  }

  /// [partial] also lists the files with only some chapters.
  Future<List<ExportItem>> listExports(
    String docId, {
    bool partial = false,
  }) async {
    final j =
        await _json(
              'GET',
              '/api/docs/$docId/exports',
              query: partial ? {'partial': 'true'} : null,
            )
            as List;
    return [for (final e in j) ExportItem.fromJson(e as Map<String, dynamic>)];
  }

  /// Starts an export; returns the job id. [chapterIds] limits it to those
  /// chapters (null: the whole book). Computers that don't tell their version
  /// ignore that and make the whole book: ask [AppState.canPickChapters].
  Future<String> startExport(
    String docId,
    String format, {
    List<String>? chapterIds,
  }) async {
    final j =
        await _json(
              'POST',
              '/api/docs/$docId/exports',
              jsonBody: {'format': format, 'chapter_ids': ?chapterIds},
              timeout: const Duration(seconds: 60),
            )
            as Map<String, dynamic>;
    return j['job_id'] as String;
  }

  /// How long following an export waits for an answer. Over a connection that
  /// went silent none comes, and the next look waits for this one.
  Duration answerWithin = const Duration(seconds: 20);

  /// Exports this phone started that the desktop still watches. Throws an
  /// [ApiException] with `notFound` on an older desktop.
  Future<List<RunningExport>> runningExports() async {
    final j =
        await _json('GET', '/phone/v1/exports/running', timeout: answerWithin)
            as Map<String, dynamic>;
    return [
      for (final e in ((j['exports'] ?? j['items']) as List? ?? const []))
        RunningExport.fromJson(e as Map<String, dynamic>),
    ];
  }

  Future<JobInfo> getJob(String jobId) async => JobInfo.fromJson(
    await _json('GET', '/api/jobs/$jobId', timeout: answerWithin)
        as Map<String, dynamic>,
  );

  Future<void> cancelExport(String jobId) async {
    await _json('POST', '/api/exports/$jobId/cancel', timeout: answerWithin);
  }

  /// Null when the export has no timeline (404, made before it existed).
  Future<Timeline?> timeline(String exportId) async {
    try {
      final j = await _json('GET', '/api/exports/$exportId/timeline');
      return Timeline.fromJson(j as Map<String, dynamic>);
    } on ApiException catch (e) {
      if (e.notFound) return null;
      rethrow;
    }
  }

  /// Raw JSON text of the timeline, or null (404). Saved next to downloads.
  Future<String?> timelineJson(String exportId) async {
    final res = await _send(
      'GET',
      '/api/exports/$exportId/timeline',
      timeout: kStallTimeout,
    );
    final body = await _readBody(res, idle: const Duration(seconds: 90));
    if (res.statusCode == 404) return null;
    if (res.statusCode != 200) throw ApiException(res.statusCode, body);
    return body;
  }

  /// Tells the desktop this phone holds the export file + timeline, so it may
  /// delete its copy. 204 and 404 (already gone) both count as done; anything
  /// else (501 from an older desktop, 5xx) throws [ApiException].
  Future<void> markDelivered(String exportId) async {
    await _json(
      'POST',
      '/api/exports/$exportId/delivered',
      retry: true,
      timeout: const Duration(seconds: 20),
      ok: const {200, 204, 404},
    );
  }

  // --- streaming playback ---

  /// The book's chunks in reading order. The same answer has their text
  /// (MBs for a big book): [onText] gets it, so [getTextChunks] needn't ask
  /// for it again.
  Future<List<StreamChunk>> getChunks(
    String docId, {
    void Function(List<TextChunk> chunks)? onText,
  }) async {
    final j =
        await _json(
              'GET',
              '/api/docs/$docId/chunks',
              timeout: const Duration(seconds: 60),
            )
            as Map<String, dynamic>;
    final list = [
      for (final c in (j['chunks'] as List? ?? const []))
        StreamChunk.fromJson(c as Map<String, dynamic>),
    ]..sort((a, b) => a.index.compareTo(b.index));
    onText?.call(_textChunks(j));
    return list;
  }

  /// The book's text, chunk by chunk, in reading order (read-along view).
  Future<List<TextChunk>> getTextChunks(String docId) async {
    final j =
        await _json(
              'GET',
              '/api/docs/$docId/chunks',
              timeout: const Duration(seconds: 60),
            )
            as Map<String, dynamic>;
    return _textChunks(j);
  }

  static List<TextChunk> _textChunks(Map<String, dynamic> j) => [
    for (final c in (j['chunks'] as List? ?? const []))
      TextChunk.fromJson(c as Map<String, dynamic>),
  ]..sort((a, b) => a.index.compareTo(b.index));

  /// The book's chapters and exact sentence ranges (the desktop's text.json).
  /// Large for a big book, so ask once and keep it.
  Future<BookText> getBookText(String docId) async {
    final j =
        await _json(
              'GET',
              '/api/docs/$docId/text',
              timeout: const Duration(seconds: 90),
            )
            as Map<String, dynamic>;
    return BookText.fromTextJson(j);
  }

  /// Word timings of a synthesized chunk, or null while it is not ready.
  Future<List<ChunkWord>?> chunkWords(
    String docId,
    String chunkId,
    String engineId,
    String voiceId,
  ) async {
    final res = await _send(
      'GET',
      '/api/docs/$docId/audio/$chunkId.json',
      query: {'e': engineId, 'v': voiceId, 's': '1.0'},
      timeout: const Duration(seconds: 20),
    );
    final body = await _readBody(res).timeout(const Duration(seconds: 20));
    if (res.statusCode == 404 || res.statusCode == 410) return null;
    if (res.statusCode != 200) throw ApiException(res.statusCode, body);
    return ChunkWord.listFromJson(jsonDecode(body) as Map<String, dynamic>);
  }

  /// Base-speed seconds per chunk (by chunk index); null = not synthesized.
  Future<List<double?>> getDurations(
    String docId,
    String engineId,
    String voiceId,
  ) async {
    final j =
        await _json(
              'GET',
              '/api/docs/$docId/audio/durations',
              query: {'e': engineId, 'v': voiceId},
              timeout: const Duration(seconds: 30),
            )
            as Map<String, dynamic>;
    return [
      for (final d in (j['durations'] as List? ?? const []))
        (d as num?)?.toDouble(),
    ];
  }

  Future<SynthesisProgress> synthesisProgress(
    String docId, {
    String? engineId,
    String? voiceId,
  }) async => SynthesisProgress.fromJson(
    await _json(
          'GET',
          '/api/docs/$docId/synthesis',
          query: {'e': ?engineId, 'v': ?voiceId},
          timeout: const Duration(seconds: 20),
        )
        as Map<String, dynamic>,
  );

  /// The voice models that can't make a part before the desktop's graphics
  /// card is ready, as the last [chunkAudio] that found none said.
  final waitsForCard = <String>{};

  /// Ogg/Opus bytes of one chunk, or null while the desktop has not
  /// synthesized it yet (404). A chunk it gave up on throws an
  /// [ApiException] with `gone` (410).
  Future<Uint8List?> chunkAudio(
    String docId,
    String chunkId,
    String engineId,
    String voiceId, {
    Duration stall = kStallTimeout,
  }) async {
    final res = await _send(
      'GET',
      '/api/docs/$docId/audio/$chunkId.opus',
      query: {'e': engineId, 'v': voiceId, 's': '1.0'},
      timeout: stall,
    );
    if (res.statusCode == 404) {
      final body = await _readBody(res, idle: stall);
      if (body.contains('"waiting_for":"graphics_card"')) {
        waitsForCard.add(engineId);
      } else {
        waitsForCard.remove(engineId);
      }
      return null;
    }
    if (res.statusCode != 200) {
      throw ApiException(res.statusCode, await _readBody(res, idle: stall));
    }
    final b = BytesBuilder(copy: false);
    final it = _body(res, stall);
    try {
      while (await it.moveNext()) {
        b.add(it.current);
      }
    } finally {
      unawaited(it.cancel());
    }
    return b.takeBytes();
  }

  /// Many chunks in one request (`POST .../audio/bundle`): each part is
  /// handed to [onPart] as soon as its bytes are in, in the order asked.
  /// False when the desktop is too old to have the route (the caller then
  /// fetches part by part); stops reading when [cancelled] says so.
  Future<bool> chunkBundle(
    String docId,
    List<String> chunkIds,
    String engineId,
    String voiceId,
    void Function(BundlePart part) onPart, {
    bool Function()? cancelled,
    Duration stall = kStallTimeout,
  }) async {
    final res = await _send(
      'POST',
      '/api/docs/$docId/audio/bundle',
      query: {'e': engineId, 'v': voiceId, 's': '1.0'},
      jsonBody: {'chunk_ids': chunkIds},
      timeout: stall,
      retry: true, // a read: safe to send again on a fresh socket
    );
    if (res.statusCode != 200) {
      final body = await _readBody(res, idle: stall);
      // An older desktop: its phone proxy's 404 for a route it doesn't
      // pass on ("Not found"), or the api's own for one it doesn't have
      // ("Not Found"). A missing book says which book instead.
      if (res.statusCode == 404 || res.statusCode == 405) {
        Object? detail;
        try {
          final j = jsonDecode(body);
          if (j is Map) detail = j['detail'];
        } catch (_) {}
        if (detail is String && detail.toLowerCase() == 'not found') {
          return false;
        }
      }
      throw ApiException(res.statusCode, body);
    }
    final parser = BundleParser();
    final it = _body(res, stall);
    try {
      while (await it.moveNext()) {
        for (final p in parser.add(it.current)) {
          onPart(p);
        }
        if (cancelled?.call() ?? false) return true;
      }
      parser.close();
    } finally {
      unawaited(it.cancel());
    }
    return true;
  }

  /// Asks the desktop to synthesize [chunkIds] next. [background] marks a
  /// download manager's look-ahead, not a listener's need: the desktop
  /// ignores it in "full" GPU mode (the queue order rules there). Older
  /// desktops ignore the field and treat it as a normal request.
  Future<void> prioritizeChunks(
    String docId,
    List<String> chunkIds, {
    bool background = false,
  }) async {
    await _json(
      'POST',
      '/api/docs/$docId/synthesis/priority',
      jsonBody: {'chunk_ids': chunkIds, if (background) 'background': true},
      timeout: const Duration(seconds: 20),
      retry: true,
    );
  }

  /// The phone stopped listening to [docId]: the desktop no longer puts it
  /// before its queue (it would for 15 minutes after the last [prioritizeChunks]).
  Future<void> pauseSynthesis(String docId) async {
    await _json(
      'POST',
      '/api/docs/$docId/synthesis/pause',
      timeout: const Duration(seconds: 5),
      retry: false,
    );
  }

  /// [age]: how long ago this was the place, asked as it is sent: a request
  /// can wait seconds for a socket. The desktop drops it when the book was
  /// read on there since (an older one saves it as it comes). [atMs]: the same
  /// by this phone's clock, which tells two places from here apart.
  Future<void> putPosition(
    String docId,
    String sentenceId,
    double offsetS, {
    Duration Function()? age,
    int? atMs,
    CancelToken? cancel,
  }) async {
    await _json(
      'PUT',
      '/api/docs/$docId/position',
      // Every later place waits for this one.
      timeout: const Duration(seconds: 10),
      cancel: cancel,
      jsonBody: () => {
        'position_sentence_id': sentenceId,
        'position_offset_s': offsetS,
        if (age != null) 'age_s': age().inMilliseconds / 1000,
        'at_ms': ?atMs,
        'client': _started,
      },
    );
  }

  // --- bookmarks and notes ---

  /// Bookmarks of every book changed since [updatedSince] (all when null),
  /// deleted ones included (they carry `deleted_at`).
  Future<List<PhoneBookmark>> listBookmarks({String? updatedSince}) async {
    final j =
        await _json(
              'GET',
              '/api/bookmarks',
              query: {'updated_since': ?updatedSince},
            )
            as List;
    return [
      for (final e in j) PhoneBookmark.fromApi(e as Map<String, dynamic>),
    ];
  }

  /// Creates or updates a bookmark (an upsert by its id; the newer
  /// `updated_at` wins). Returns what the desktop now has.
  Future<PhoneBookmark> putBookmark(PhoneBookmark b) async {
    final j =
        await _json(
              'POST',
              '/api/docs/${b.docId}/bookmarks',
              jsonBody: b.toApiBody(),
            )
            as Map<String, dynamic>;
    return PhoneBookmark.fromApi(j);
  }

  Future<void> deleteBookmark(String id, {String? deletedAt}) =>
      _json('DELETE', '/api/bookmarks/$id', query: {'deleted_at': ?deletedAt});

  // --- language learning (#325) ---

  /// The translation beside a book; null when it has none (or not yet).
  Future<ReferenceText?> getReferenceText(String docId) async {
    try {
      final j = await _json(
        'GET',
        '/api/docs/$docId/reference/text',
        timeout: const Duration(seconds: 30),
      );
      return ReferenceText.fromJson(j as Map<String, dynamic>);
    } on ApiException catch (e) {
      if (e.notFound || e.status == 409) return null;
      rethrow;
    }
  }

  /// What stands beside a book, or null for nothing.
  Future<ReferenceState?> getReference(String docId) async =>
      ReferenceState.fromJson(
        await _json(
          'GET',
          '/api/docs/$docId/reference',
          timeout: const Duration(seconds: 20),
        ),
      );

  /// Puts another book ([bookId]) beside it, or has it translated into
  /// [translateTo]: exactly one of them.
  Future<ReferenceState?> setReference(
    String docId, {
    String? bookId,
    String? translateTo,
  }) async => ReferenceState.fromJson(
    await _json(
      'PUT',
      '/api/docs/$docId/reference',
      jsonBody: {
        'reference_document_id': ?bookId,
        'translate_to': ?translateTo,
      },
      timeout: const Duration(seconds: 20),
    ),
  );

  Future<void> removeReference(String docId) => _json(
    'DELETE',
    '/api/docs/$docId/reference',
    timeout: const Duration(seconds: 20),
  );

  /// Matches (or translates) once more after it failed.
  Future<void> retryReference(String docId) => _json(
    'POST',
    '/api/docs/$docId/reference/retry',
    timeout: const Duration(seconds: 20),
  );

  /// Learning on or off for a book.
  Future<void> setLearning(String docId, bool on) => _json(
    'PATCH',
    '/api/docs/$docId/settings',
    jsonBody: {'learning': on},
    timeout: const Duration(seconds: 20),
  );

  /// In the library for good: the computer doesn't delete it after a while.
  Future<void> keepBook(String docId) => _json(
    'PATCH',
    '/api/docs/$docId/settings',
    jsonBody: {'ephemeral': false},
    timeout: const Duration(seconds: 20),
  );

  /// The models that match and translate books.
  Future<List<LearningAsset>> learningModels() async => [
    for (final m
        in await _json(
              'GET',
              '/api/learning/models',
              timeout: const Duration(seconds: 20),
            )
            as List)
      LearningAsset.fromJson(m as Map<String, dynamic>),
  ];

  /// The dictionary for the words of [language], there or not; null when
  /// there is none.
  Future<DictionaryChoice?> dictionaryFor(String language) async {
    final j = await _json(
      'GET',
      '/api/learning/dictionaries/$language',
      timeout: const Duration(seconds: 20),
    );
    return j is Map<String, dynamic> ? DictionaryChoice.fromJson(j) : null;
  }

  /// The computer gets a dictionary; [dictionaryProgress] says how far it is.
  Future<void> installDictionary(String learning, String reading) => _json(
    'PUT',
    '/api/learning/dictionaries/$learning/$reading',
    timeout: const Duration(seconds: 20),
  );

  Future<DictionaryProgress?> dictionaryProgress(
    String learning,
    String reading,
  ) async {
    final all =
        await _json(
              'GET',
              '/api/learning/dictionaries',
              timeout: const Duration(seconds: 20),
            )
            as List;
    for (final d in all.whereType<Map<String, dynamic>>()) {
      if (d['learning'] == learning && d['reading'] == reading) {
        return (
          installed: d['installed'] == true,
          percent: (d['progress'] as num?)?.toDouble(),
          error: d['error'] as String?,
        );
      }
    }
    return null;
  }

  /// The words of each sentence of a chapter, by sentence id.
  Future<Map<String, List<WordToken>>> chapterWords(
    String docId,
    String chapterId,
  ) async => chapterWordsFromJson(
    await _json(
          'GET',
          '/api/docs/$docId/words',
          query: {'chapter': chapterId},
          timeout: const Duration(seconds: 30),
        )
        as Map<String, dynamic>,
  );

  /// [reading], [before] and [after] tell which of several words written the
  /// same is meant (Chinese and Japanese).
  Future<WordLookup> lookUp(
    String language,
    String word,
    String lemma, {
    String? reading,
    String before = '',
    String after = '',
  }) async => WordLookup.fromJson(
    await _json(
          'GET',
          '/api/words/lookup',
          query: {
            'language': language,
            'word': word,
            'lemma': lemma,
            'reading': ?reading,
            if (before.isNotEmpty) 'before': before,
            if (after.isNotEmpty) 'after': after,
          },
          timeout: const Duration(seconds: 20),
        )
        as Map<String, dynamic>,
  );

  Future<List<SavedWord>> savedWords() async => [
    for (final w
        in await _json(
              'GET',
              '/api/words',
              query: {'saved': 'true'},
              timeout: const Duration(seconds: 20),
            )
            as List)
      SavedWord.fromJson(w as Map<String, dynamic>),
  ];

  /// Which word of [translation] says [word], which stands between [before]
  /// and [after]; null when none is likely to.
  Future<SaidHere?> findInTranslation({
    required String before,
    required String word,
    required String after,
    required String language,
    required String translation,
    required String translationLanguage,
    required List<String> meanings,
    required String meaningsLanguage,
  }) async {
    final j = await _json(
      'POST',
      '/api/words/in-sentence',
      jsonBody: {
        'before': before,
        'word': word,
        'after': after,
        'language': language,
        'translation': translation,
        'translation_language': translationLanguage,
        'meanings': meanings.take(80).toList(),
        'meanings_language': meaningsLanguage,
      },
      timeout: const Duration(seconds: 30),
    );
    return j is Map<String, dynamic> ? SaidHere.fromJson(j) : null;
  }

  /// Saves a word, or changes only what [body] names of it.
  Future<void> putWord(
    String language,
    String lemma,
    Map<String, Object?> body,
  ) => _json(
    'PUT',
    '/api/words/$language/${Uri.encodeComponent(lemma)}',
    jsonBody: body,
    timeout: const Duration(seconds: 20),
  );

  /// A word or sentence out loud (Ogg/Opus); slow the first time.
  Future<Uint8List> say(String language, String text, {String? docId}) async {
    final res = await _send(
      'GET',
      '/api/learning/say',
      query: {'language': language, 'text': text, 'doc_id': ?docId},
      timeout: const Duration(seconds: 60),
    );
    if (res.statusCode != 200) {
      throw ApiException(
        res.statusCode,
        await _readBody(res, idle: kStallTimeout),
      );
    }
    final b = BytesBuilder(copy: false);
    await for (final c in res.timeout(kStallTimeout)) {
      b.add(c);
    }
    return b.takeBytes();
  }

  // --- listening stats ---

  /// Sends a listening session (an upsert by its id, so a growing session or
  /// a retry never double counts).
  Future<void> postListeningSession(PhoneSession s) =>
      _json('POST', '/api/stats/sessions', jsonBody: s.toApiBody());

  /// Tells the desktop what this phone is playing ("Playing on your phone").
  Future<void> putNowPlaying(Map<String, Object?> body) =>
      _json('PUT', '/api/phone/now-playing', jsonBody: body, retry: false);

  /// The phone stopped playing.
  Future<void> clearNowPlaying() =>
      _json('DELETE', '/api/phone/now-playing', retry: false);

  // --- Kotoba Connect (docs/kotoba-connect.md) ---

  /// `GET /api/phone/remote`: the long-lived SSE stream of the desktop's
  /// commands and now-playing. Rides one pool socket for as long as it is
  /// open (the desktop dials a replacement idle socket, as for the inbox
  /// long-poll). The desktop sends `: ping` about every 15 s; [idle] without
  /// any bytes ends the stream with a [TimeoutException]. Cancelling the
  /// subscription closes the socket. [onOpen] fires once the 200 arrives.
  Stream<SseEvent> remoteEvents({
    Duration idle = const Duration(seconds: 45),
    void Function(String comment)? onComment,
    void Function()? onOpen,
    String? deviceName,
  }) async* {
    final name = deviceName?.trim();
    final res = await _send(
      'GET',
      '/api/phone/remote',
      query: name != null && name.isNotEmpty ? {'device_name': name} : null,
      headers: {HttpHeaders.acceptHeader: 'text/event-stream'},
      timeout: const Duration(seconds: 20),
      retry: false,
    );
    if (res.statusCode != 200) {
      final body = await _readBody(res, idle: const Duration(seconds: 5));
      throw ApiException(res.statusCode, body);
    }
    onOpen?.call();
    yield* SseParser.parse(res.timeout(idle), onComment: onComment);
  }

  /// `POST /api/desktop/command`: a command for the desktop's web player.
  /// Throws [ApiException] / I/O errors; the caller shows a quiet message.
  Future<void> postDesktopCommand(Map<String, Object?> command) => _json(
    'POST',
    '/api/desktop/command',
    jsonBody: command,
    retry: false,
    timeout: const Duration(seconds: 8),
  );

  /// `GET /api/desktop/now-playing`: the desktop player's state (null: none).
  Future<Map<String, dynamic>?> getDesktopNowPlaying() async {
    final j = await _json(
      'GET',
      '/api/desktop/now-playing',
      timeout: const Duration(seconds: 8),
    );
    return j is Map<String, dynamic> ? j : null;
  }

  /// Downloads `/api/exports/{id}/download` to [dest], resuming a leftover
  /// `<dest>.part` with a Range request, then renames it into place.
  ///
  /// A stalled desktop ([stall] without response headers or without a new
  /// chunk) throws [TimeoutException]; the `.part` is kept so a retry resumes.
  /// Cancelling aborts at once.
  Future<File> download(
    String exportId,
    File dest, {
    ProgressCallback? onProgress,
    CancelToken? cancel,
    Duration stall = kStallTimeout,
  }) async {
    final part = File('${dest.path}.part');
    await part.parent.create(recursive: true);
    var have = await part.exists() ? await part.length() : 0;

    Future<HttpClientResponse> request(int from) => _send(
      'GET',
      '/api/exports/$exportId/download',
      headers: from > 0 ? {HttpHeaders.rangeHeader: 'bytes=$from-'} : null,
      timeout: stall,
      cancel: cancel,
    );

    Future<void> discard(HttpClientResponse r) => r.listen((_) {}).cancel();

    Future<HttpClientResponse> restart() async {
      if (await part.exists()) await part.delete();
      have = 0;
      return request(0);
    }

    var res = await request(have);
    if (res.statusCode == 416) {
      // `Content-Range: bytes */N`: if N is what we already hold, the .part
      // is the whole file. Otherwise it is stale/oversized: start over.
      final cr = parseContentRange(
        res.headers.value(HttpHeaders.contentRangeHeader),
      );
      await discard(res);
      if (have > 0 && cr != null && cr.total == have) {
        onProgress?.call(have, have);
        if (await dest.exists()) await dest.delete();
        return part.rename(dest.path);
      }
      res = await restart();
    }
    if (res.statusCode == 206) {
      final cr = parseContentRange(
        res.headers.value(HttpHeaders.contentRangeHeader),
      );
      if (cr == null || cr.start != have) {
        // Not the bytes we asked for: appending would corrupt the file.
        await discard(res);
        res = await restart();
      }
    }
    if (res.statusCode != 200 && res.statusCode != 206) {
      throw ApiException(res.statusCode, await _readBody(res, idle: stall));
    }
    final resumed = res.statusCode == 206;
    if (!resumed) have = 0; // server ignored Range: overwrite
    int? total;
    if (resumed) {
      final cr = parseContentRange(
        res.headers.value(HttpHeaders.contentRangeHeader),
      );
      total =
          cr?.total ??
          (res.contentLength >= 0 ? have + res.contentLength : null);
    } else {
      total = res.contentLength >= 0 ? res.contentLength : null;
    }

    // Each piece is on its way to the disk before the next one is read: a
    // full phone stops the download there and then, and a slow one isn't
    // sent more than it can keep in memory.
    final out = await part.open(
      mode: resumed ? FileMode.append : FileMode.write,
    );
    var done = have;
    var lastReport = DateTime.fromMillisecondsSinceEpoch(0);
    final it = _body(res, stall);
    final off = cancel?.listen(() => unawaited(it.cancel()));
    try {
      // moveNext completes false when cancelled mid-wait.
      while (await it.moveNext()) {
        if (cancel?.isCancelled ?? false) break;
        final chunk = it.current;
        await out.writeFrom(chunk);
        done += chunk.length;
        final now = DateTime.now();
        if (now.difference(lastReport).inMilliseconds >= 200) {
          lastReport = now;
          onProgress?.call(done, total);
        }
      }
      if (cancel?.isCancelled ?? false) throw TransferCancelled();
      // Really on the disk: the computer deletes its copy after this.
      await out.flush();
    } finally {
      off?.call();
      unawaited(it.cancel());
      await out.close();
    }
    if (total != null && done < total) {
      throw const HttpException('Download ended early');
    }
    onProgress?.call(done, total ?? done);
    if (await dest.exists()) await dest.delete();
    return part.rename(dest.path);
  }

  /// Streams [file] to `POST /api/docs` as multipart/form-data (field `file`).
  /// [reuse]: if the desktop has this very file already, it answers with that
  /// book instead of adding a copy (desktops up to 0.2.0 ignore it).
  Future<DocSummary> uploadDocument(
    File file, {
    String? filename,
    String? mime,
    bool reuse = false,
    ProgressCallback? onProgress,
    CancelToken? cancel,
    Duration stall = kStallTimeout,
    Duration responseTimeout = const Duration(seconds: 60),
  }) async {
    final name = sanitizeMultipartFilename(
      filename ?? file.uri.pathSegments.last,
    );
    final boundary =
        '----kotoba${Random.secure().nextInt(1 << 32).toRadixString(16)}'
        '${DateTime.now().microsecondsSinceEpoch}';
    final head = utf8.encode(
      '--$boundary\r\n'
      'Content-Disposition: form-data; name="file"; filename="$name"\r\n'
      'Content-Type: ${mime ?? 'application/octet-stream'}\r\n\r\n',
    );
    final tail = utf8.encode('\r\n--$boundary--\r\n');
    final size = await file.length();

    final req = await _http.openUrl(
      'POST',
      _uri('/api/docs', reuse ? {'reuse': 'true'} : null),
    );
    final off = cancel?.listen(() => req.abort(TransferCancelled()));
    try {
      if (credentials != null) {
        req.headers.set(
          HttpHeaders.authorizationHeader,
          'Bearer ${credentials!.bearer}',
        );
      }
      req.headers.set(
        HttpHeaders.contentTypeHeader,
        'multipart/form-data; boundary=$boundary',
      );
      req.contentLength = head.length + size + tail.length;
      req.add(head);
      var sent = 0;
      final it = StreamIterator(file.openRead());
      try {
        while (await it.moveNext()) {
          if (cancel?.isCancelled ?? false) throw TransferCancelled();
          final chunk = it.current;
          req.add(chunk);
          sent += chunk.length;
          onProgress?.call(sent, size);
          // Respect back-pressure so we stream rather than buffer the whole
          // file; a peer that stops reading stalls the flush.
          await req.flush().timeout(
            stall,
            onTimeout: () {
              req.abort();
              throw TimeoutException('Desktop stopped accepting data', stall);
            },
          );
          _moved();
        }
      } finally {
        await it.cancel();
      }
      req.add(tail);
      final res = await req.close().timeout(
        responseTimeout,
        onTimeout: () {
          req.abort();
          throw TimeoutException(
            'Desktop did not answer the upload',
            responseTimeout,
          );
        },
      );
      final body = await _readBody(res, idle: stall);
      if (res.statusCode != 200 && res.statusCode != 201) {
        throw ApiException(res.statusCode, body);
      }
      return _doc(jsonDecode(body) as Map<String, dynamic>);
    } catch (e) {
      // An abort surfaces as an arbitrary I/O error; the caller cares that it
      // was a cancel.
      if (e is! TransferCancelled && (cancel?.isCancelled ?? false)) {
        throw TransferCancelled();
      }
      rethrow;
    } finally {
      off?.call();
    }
  }
}

/// How long the desktop may stay silent (no response headers / no new
/// chunk / no accepted upload data) before a transfer fails.
const kStallTimeout = Duration(seconds: 30);

/// Parsed `Content-Range` (`bytes a-b/total` or `bytes */total`).
class ContentRange {
  const ContentRange(this.start, this.end, this.total);
  final int? start;
  final int? end;
  final int? total;
}

ContentRange? parseContentRange(String? v) {
  if (v == null) return null;
  final m = RegExp(
    r'^\s*bytes\s+(?:(\d+)-(\d+)|\*)/(\d+|\*)\s*$',
  ).firstMatch(v);
  if (m == null) return null;
  return ContentRange(
    int.tryParse(m.group(1) ?? ''),
    int.tryParse(m.group(2) ?? ''),
    int.tryParse(m.group(3) ?? ''),
  );
}

/// Makes [s] safe inside a multipart `filename="..."`: no quotes,
/// backslashes, CR/LF or other control characters.
String sanitizeMultipartFilename(String s) {
  final c = s.replaceAll(RegExp(r'[\x00-\x1f\x7f"\\]'), '_');
  return c.isEmpty ? 'book' : c;
}

/// A transfer ended because nothing came in over its connection while the
/// desktop answered on another ([KotobaApi.dropStalled]): ask again.
class TransferStalled implements Exception {
  @override
  String toString() => 'TransferStalled';
}

/// A response being read: a [TimeoutException] after [stall] without a
/// chunk, a [TransferStalled] once [KotobaApi.dropStalled] ended it.
class _Read implements StreamIterator<List<int>> {
  _Read(this._api, this._it, this.stall) {
    _api._reads.add(this);
  }
  final KotobaApi _api;
  final StreamIterator<List<int>> _it;
  final Duration stall;
  DateTime at = DateTime.now();
  bool _stopped = false;

  void stop() {
    _stopped = true;
    unawaited(cancel());
  }

  @override
  List<int> get current => _it.current;

  @override
  Future<bool> moveNext() async {
    // A cancel mid-wait makes the inner one complete with false.
    final more = await _it.moveNext().timeout(stall);
    if (_stopped) throw TransferStalled();
    if (more) {
      at = DateTime.now();
      _api._moved();
    }
    return more;
  }

  @override
  Future<void> cancel() async {
    _api._reads.remove(this);
    await _it.cancel();
  }
}
