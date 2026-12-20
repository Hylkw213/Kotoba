// Reading and joining the WAV files Android's text-to-speech writes. Pure
// Dart.
import 'dart:math' as math;
import 'dart:typed_data';

/// The samples of one WAV file (16-bit PCM).
class Pcm {
  const Pcm(this.rate, this.channels, this.data);
  final int rate;
  final int channels;
  final Uint8List data;

  int get _frameBytes => 2 * channels;
  int get frames => data.length ~/ _frameBytes;
  double get seconds => frames / rate;

  /// [seconds] of silence in this format.
  Pcm silence(double seconds) =>
      Pcm(rate, channels, Uint8List((seconds * rate).round() * _frameBytes));
}

/// Reads a 16-bit PCM WAV; throws [FormatException] on anything else or on a
/// file with no sound in it (an engine that stopped before writing).
Pcm readWav(Uint8List bytes) {
  String tag(int at) => String.fromCharCodes(bytes, at, at + 4);
  if (bytes.length < 12 || tag(0) != 'RIFF' || tag(8) != 'WAVE') {
    throw const FormatException('not a WAV file');
  }
  final d = ByteData.sublistView(bytes);
  int? rate, channels;
  var at = 12;
  while (at + 8 <= bytes.length) {
    final size = d.getUint32(at + 4, Endian.little);
    final body = at + 8;
    if (tag(at) == 'fmt ' && body + 16 <= bytes.length) {
      channels = d.getUint16(body + 2, Endian.little);
      rate = d.getUint32(body + 4, Endian.little);
      if (d.getUint16(body + 14, Endian.little) != 16) {
        throw const FormatException('not 16-bit');
      }
    } else if (tag(at) == 'data') {
      if (rate == null || channels == null || rate <= 0 || channels <= 0) {
        throw const FormatException('no format');
      }
      // Some engines never fill the size in: take what is there.
      var end = math.min(body + size, bytes.length);
      if (size == 0) end = bytes.length;
      final frame = 2 * channels;
      end -= (end - body) % frame;
      if (end <= body) throw const FormatException('no audio');
      return Pcm(rate, channels, Uint8List.sublistView(bytes, body, end));
    }
    at = body + size + (size & 1);
  }
  throw const FormatException('no audio');
}

/// One WAV file of [parts] (all in the same format) after each other.
Uint8List joinWav(List<Pcm> parts) {
  final f = parts.first;
  var n = 0;
  for (final p in parts) {
    if (p.rate != f.rate || p.channels != f.channels) {
      throw const FormatException('formats differ');
    }
    n += p.data.length;
  }
  final out = Uint8List(44 + n);
  final d = ByteData.sublistView(out);
  void tag(int at, String s) => out.setAll(at, s.codeUnits);
  tag(0, 'RIFF');
  d.setUint32(4, 36 + n, Endian.little);
  tag(8, 'WAVEfmt ');
  d
    ..setUint32(16, 16, Endian.little)
    ..setUint16(20, 1, Endian.little)
    ..setUint16(22, f.channels, Endian.little)
    ..setUint32(24, f.rate, Endian.little)
    ..setUint32(28, f.rate * 2 * f.channels, Endian.little)
    ..setUint16(32, 2 * f.channels, Endian.little)
    ..setUint16(34, 16, Endian.little);
  tag(36, 'data');
  d.setUint32(40, n, Endian.little);
  var at = 44;
  for (final p in parts) {
    out.setAll(at, p.data);
    at += p.data.length;
  }
  return out;
}
