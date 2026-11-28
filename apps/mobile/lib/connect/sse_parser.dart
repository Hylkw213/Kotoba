import 'dart:async';
import 'dart:convert';

/// One server-sent event: its `event:` name and the joined `data:` lines.
class SseEvent {
  const SseEvent(this.event, this.data);
  final String event;
  final String data;

  @override
  String toString() => 'SseEvent($event, $data)';
}

/// Turns the text of an SSE response into events. Comment lines (`: ping`)
/// are not events but are reported through [onComment] so the caller can
/// tell the stream is alive. Handles `\n`, `\r\n` and `\r` line ends and
/// events split across chunks. An event without `data:` is dropped.
class SseParser {
  SseParser({this.onComment});

  final void Function(String comment)? onComment;

  final StringBuffer _line = StringBuffer();
  bool _sawCr = false;
  String _event = '';
  final List<String> _data = [];

  /// Feeds [chunk]; returns the events it completed.
  List<SseEvent> add(String chunk) {
    final out = <SseEvent>[];
    for (var i = 0; i < chunk.length; i++) {
      final ch = chunk[i];
      if (ch == '\n') {
        if (_sawCr) {
          _sawCr = false; // the LF of a CRLF: line already handled
          continue;
        }
        _endLine(out);
      } else if (ch == '\r') {
        _sawCr = true;
        _endLine(out);
      } else {
        _sawCr = false;
        _line.write(ch);
      }
    }
    return out;
  }

  void _endLine(List<SseEvent> out) {
    final line = _line.toString();
    _line.clear();
    if (line.isEmpty) {
      if (_data.isNotEmpty) {
        out.add(
          SseEvent(_event.isEmpty ? 'message' : _event, _data.join('\n')),
        );
      }
      _event = '';
      _data.clear();
      return;
    }
    if (line.startsWith(':')) {
      onComment?.call(line.substring(1).trim());
      return;
    }
    final colon = line.indexOf(':');
    final field = colon < 0 ? line : line.substring(0, colon);
    var value = colon < 0 ? '' : line.substring(colon + 1);
    if (value.startsWith(' ')) value = value.substring(1);
    if (field == 'event') {
      _event = value;
    } else if (field == 'data') {
      _data.add(value);
    }
  }

  /// Parses a whole byte stream into events (comments go to [onComment]).
  static Stream<SseEvent> parse(
    Stream<List<int>> bytes, {
    void Function(String comment)? onComment,
  }) async* {
    final p = SseParser(onComment: onComment);
    await for (final s in bytes.transform(utf8.decoder)) {
      for (final e in p.add(s)) {
        yield e;
      }
    }
  }
}
