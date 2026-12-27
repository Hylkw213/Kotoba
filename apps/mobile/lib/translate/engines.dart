import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'package:path/path.dart' as p;

import '../logic/prepare_estimate.dart' show languageName;
import 'model_store.dart';
import 'models.dart';

class TranslationFailed implements Exception {
  const TranslationFailed(this.message, [this.detail = '']);
  final String message;

  /// The last the engine itself said, for the log.
  final String detail;
  @override
  String toString() => message;
}

/// Translates sentences with a model that is on the phone. The model runs as
/// a program of its own, so its memory comes back when it stops, and when
/// Android ends it for taking too much the app goes on.
abstract class TranslationEngine {
  /// How many sentences to hand over at once.
  int get batch;

  /// One translation for each of [sentences]; empty for one it can't do.
  Future<List<String>> translate(List<String> sentences);
  Future<void> close();
}

/// Opens the engine for [model]. [programs] is where Android keeps the app's
/// native code (the only place it may run programs from), [temp] a folder for
/// the socket.
TranslationEngine openEngine(
  TranslationModel model, {
  required List<ModelPack> packs,
  required ModelStore store,
  required String to,
  required String programs,
  required Directory temp,
}) => switch (model) {
  TranslationModel.firefox => FirefoxEngine(
    program: p.join(programs, 'libkotoba_bergamot.so'),
    folders: [for (final k in packs) (k, store.pathOf(k))],
  ),
  TranslationModel.hymt => HyMtEngine(
    program: p.join(programs, 'libkotoba_llama.so'),
    model: p.join(store.pathOf(packs.single), packs.single.files.single.name),
    to: to,
    temp: temp,
  ),
};

/// The end of what a program says on [stream], however much it is.
class _Said {
  _Said(Stream<List<int>> stream) {
    done = stream
        .transform(const Utf8Decoder(allowMalformed: true))
        .forEach((s) {
          text += s;
          if (text.length > 2000) text = text.substring(text.length - 2000);
        })
        .catchError((Object _) {});
  }
  String text = '';
  late final Future<void> done;
}

int get _threads => (Platform.numberOfProcessors ~/ 2).clamp(1, 4);

/// Firefox's own translation engine (Bergamot). One run per batch: it starts
/// in about a second.
class FirefoxEngine implements TranslationEngine {
  FirefoxEngine({required this.program, required this.folders});
  final String program;
  final List<(ModelPack, String)> folders;
  Process? _running;
  bool _closed = false;

  /// It has translated something: when it stops, the sentence is to blame.
  bool _works = false;

  @override
  int get batch => 24;

  static String config(ModelPack pack) {
    String name(String start) =>
        pack.files.firstWhere((f) => f.name.startsWith(start)).name;
    final one = pack.files.any((f) => f.name.startsWith('vocab'));
    return '''
relative-paths: true
models: [${name('model')}]
vocabs: [${one ? name('vocab') : name('srcvocab')}, ${one ? name('vocab') : name('trgvocab')}]
shortlist: [${name('lex')}, false]
beam-size: 1
normalize: 1.0
word-penalty: 0
max-length-break: 128
mini-batch-words: 1024
max-length-factor: 2.0
skip-cost: true
quiet: true
quiet-translation: true
gemm-precision: int8shiftAlphaAll
alignment: soft
ssplit-mode: sentence
''';
  }

  @override
  Future<List<String>> translate(List<String> sentences) async {
    var lines = sentences;
    for (final (pack, folder) in folders) {
      lines = await _run(pack, folder, lines);
    }
    return lines;
  }

  Future<List<String>> _run(
    ModelPack pack,
    String folder,
    List<String> lines,
  ) async {
    if (_closed) throw const TranslationFailed('Stopped.');
    final config = File(p.join(folder, 'config.yml'));
    await config.writeAsString(FirefoxEngine.config(pack));
    final r = _running = await Process.start(program, [
      '--model-config-paths',
      config.path,
      '--cpu-threads',
      '$_threads',
    ]);
    final out = r.stdout.transform(utf8.decoder).join();
    final said = _Said(r.stderr);
    if (_closed) r.kill(); // while it was starting
    try {
      r.stdin.add(utf8.encode('${lines.join('\n')}\n'));
      await r.stdin.close();
    } catch (_) {} // it ended early: its exit code tells
    final code = await r.exitCode;
    _running = null;
    if (code != 0) {
      await said.done;
      // Not when it was closed, or Android ended it (its memory).
      final sentence = !_closed && code != -ProcessSignal.sigkill.signalNumber;
      if (sentence && lines.length > 1) return _oneByOne(pack, folder, lines);
      if (sentence && _works) return const [''];
      throw TranslationFailed(
        'The translation model stopped working.',
        'exit code $code: ${said.text}',
      );
    }
    _works = true;
    final got = (await out).trimRight().split('\n');
    if (got.length == lines.length) return [for (final l in got) l.trim()];
    // Which line is whose can't be told any more: one by one.
    if (lines.length == 1) return [got.join(' ').trim()];
    return _oneByOne(pack, folder, lines);
  }

  Future<List<String>> _oneByOne(
    ModelPack pack,
    String folder,
    List<String> lines,
  ) async {
    final out = <String?>[];
    TranslationFailed? failed;
    for (final l in lines) {
      try {
        out.add((await _run(pack, folder, [l])).single);
      } on TranslationFailed catch (e) {
        if (_closed) rethrow;
        failed = e;
        out.add(null);
      }
    }
    // None of them: it is the engine, not the sentences.
    if (failed != null && out.every((t) => t == null)) throw failed;
    return [for (final t in out) t ?? ''];
  }

  @override
  Future<void> close() async {
    _closed = true;
    _running?.kill();
  }
}

/// Hy-MT3 on llama.cpp, kept loaded while it is needed. It listens on a
/// socket in the app's private folder, so no port is opened and no other app
/// can reach it.
class HyMtEngine implements TranslationEngine {
  HyMtEngine({
    required this.program,
    required this.model,
    required this.to,
    required this.temp,
  });
  final String program, model, to;
  final Directory temp;
  Process? _server;
  HttpClient? _client;
  bool _ended = false, _closed = false;
  _Said? _said;

  @override
  int get batch => 1;

  Future<void> _start() async {
    if (_server != null && !_ended) return;
    final socket = File(p.join(temp.path, 'mt.sock'));
    try {
      await socket.delete();
    } catch (_) {} // there was none
    _ended = false;
    if (_closed) throw const TranslationFailed('Stopped.');
    final s = _server = await Process.start(program, [
      '-m', model, //
      '--jinja', '-c', '2048', '-np', '1', '-t', '$_threads',
      '--host', socket.path,
    ]);
    unawaited(s.stdout.drain<void>().catchError((Object _) {}));
    _said = _Said(s.stderr);
    unawaited(s.exitCode.then((_) => _ended = true));
    if (_closed) s.kill(); // while it was starting
    _client = HttpClient()
      ..connectionFactory = (_, _, _) => Socket.startConnect(
        InternetAddress(socket.path, type: InternetAddressType.unix),
        0,
      );
    final until = DateTime.now().add(const Duration(minutes: 3));
    while (DateTime.now().isBefore(until)) {
      if (_ended) {
        throw _stopped;
      }
      try {
        final r = await (await _client!.getUrl(
          Uri.parse('http://localhost/health'),
        )).close();
        await r.drain<void>();
        if (r.statusCode == 200) return;
      } catch (_) {} // not up yet
      await Future<void>.delayed(const Duration(milliseconds: 300));
    }
    throw TranslationFailed(
      'The translation model took too long to start.',
      _said?.text ?? '',
    );
  }

  /// Android ends a program that takes too much without a word.
  TranslationFailed get _stopped => TranslationFailed(
    'The translation model stopped. This phone may have too little free '
    'memory for it: close other apps, or choose Firefox.',
    _said?.text ?? '',
  );

  /// The wording its makers trained it on.
  String prompt(String text) =>
      'Translate the following text into ${languageName(to)}. Note that you '
      'should **only output the translated result without any additional '
      'explanation**:\n\n$text';

  @override
  Future<List<String>> translate(List<String> sentences) async {
    await _start();
    final out = <String>[];
    for (final s in sentences) {
      try {
        final q = await _client!.postUrl(
          Uri.parse('http://localhost/v1/chat/completions'),
        );
        q.headers.contentType = ContentType.json;
        q.add(
          utf8.encode(
            jsonEncode({
              'messages': [
                {'role': 'user', 'content': prompt(s)},
              ],
              'temperature': 0,
              'repeat_penalty': 1.05,
              'max_tokens': 600,
            }),
          ),
        );
        final r = await q.close();
        final body = await r.transform(utf8.decoder).join();
        if (r.statusCode != 200) {
          out.add(''); // too long for it, mostly
          continue;
        }
        final j = jsonDecode(body) as Map<String, dynamic>;
        final text =
            (((j['choices'] as List).first as Map)['message'] as Map)['content']
                as String;
        out.add(text.trim().replaceAll(RegExp(r'\s+'), ' '));
      } catch (e) {
        if (_ended) throw _stopped;
        throw TranslationFailed(
          "The translation model couldn't translate a sentence.",
          '$e: ${_said?.text}',
        );
      }
    }
    return out;
  }

  @override
  Future<void> close() async {
    _closed = true;
    _client?.close(force: true);
    _server?.kill();
    _server = null;
  }
}
