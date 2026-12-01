import 'dart:convert';
import 'dart:typed_data';

/// One chunk of a `POST .../audio/bundle` response: its padded audio and
/// word-timing meta when [ready], or why not.
class BundlePart {
  const BundlePart(this.id, this.status, {this.audio, this.meta, this.error});
  final String id;

  /// `ready`, `pending` (not made yet) or `failed` (the desktop gave up).
  final String status;
  final Uint8List? audio;
  final Map<String, dynamic>? meta;
  final String? error;

  bool get ready => status == 'ready' && audio != null;
  bool get failed => status == 'failed';
}

/// Splits a bundle byte stream into [BundlePart]s as bytes arrive. Each
/// part on the wire: a 4-byte big-endian header length, the JSON header
/// (`id`, `status`, `audio` and `meta` byte lengths, maybe `error`), the
/// audio bytes, then the meta JSON bytes (`apps/api` `_bundle_frame`).
class BundleParser {
  final _chunks = <Uint8List>[];
  int _buffered = 0;
  Map<String, dynamic>? _head; // read, waiting for its body
  int _headBody = 0;

  /// Bytes received but not yet part of a complete part.
  int get pending => _buffered;

  /// Feeds [bytes]; returns the parts they completed.
  List<BundlePart> add(List<int> bytes) {
    if (bytes.isEmpty) return const [];
    _chunks.add(bytes is Uint8List ? bytes : Uint8List.fromList(bytes));
    _buffered += bytes.length;
    final out = <BundlePart>[];
    while (true) {
      if (_head == null) {
        if (_buffered < 4) break;
        final n = ByteData.sublistView(_peek(4)).getUint32(0);
        if (_buffered < 4 + n) break;
        _take(4);
        final h = jsonDecode(utf8.decode(_take(n)));
        if (h is! Map<String, dynamic>) {
          throw const FormatException('bad bundle header');
        }
        _head = h;
        _headBody = _len(h['audio']) + _len(h['meta']);
      }
      if (_buffered < _headBody) break;
      final h = _head!;
      _head = null;
      final audio = _take(_len(h['audio']));
      final metaBytes = _take(_len(h['meta']));
      final meta = metaBytes.isEmpty
          ? null
          : jsonDecode(utf8.decode(metaBytes));
      out.add(
        BundlePart(
          h['id'] as String,
          h['status'] as String? ?? 'pending',
          audio: audio.isEmpty ? null : audio,
          meta: meta is Map<String, dynamic> ? meta : null,
          error: h['error'] as String?,
        ),
      );
    }
    return out;
  }

  /// Throws when the stream ended in the middle of a part.
  void close() {
    if (_buffered > 0 || _head != null) {
      throw const FormatException('bundle cut off mid-part');
    }
  }

  static int _len(Object? v) {
    if (v is int && v >= 0) return v;
    throw const FormatException('bad bundle length');
  }

  Uint8List _peek(int n) {
    final b = BytesBuilder(copy: false);
    var need = n;
    for (final c in _chunks) {
      if (need == 0) break;
      final take = c.length < need ? c.length : need;
      b.add(Uint8List.sublistView(c, 0, take));
      need -= take;
    }
    return b.takeBytes();
  }

  Uint8List _take(int n) {
    if (n == 0) return Uint8List(0);
    // Common case: the whole piece sits in the first chunk (no copy).
    final first = _chunks.first;
    if (first.length >= n) {
      final out = Uint8List.sublistView(first, 0, n);
      if (first.length == n) {
        _chunks.removeAt(0);
      } else {
        _chunks[0] = Uint8List.sublistView(first, n);
      }
      _buffered -= n;
      return Uint8List.fromList(out); // own copy: the chunk may be large
    }
    final out = Uint8List(n);
    var off = 0;
    while (off < n) {
      final c = _chunks.first;
      final take = c.length <= n - off ? c.length : n - off;
      out.setRange(off, off + take, c);
      off += take;
      if (take == c.length) {
        _chunks.removeAt(0);
      } else {
        _chunks[0] = Uint8List.sublistView(c, take);
      }
    }
    _buffered -= n;
    return out;
  }
}
