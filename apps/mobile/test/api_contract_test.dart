// The models in lib/protocol are written by hand, with defaults for what an
// older computer doesn't send. Those defaults would also hide a field the
// api renamed, so this parses the api's own examples and compares values.
//
// The examples (fixtures/api) are made by the api: see
// apps/api/tests/test_phone_fixtures.py. `just generate-phone-fixtures`
// writes them. No value in them is the api's default.
import 'dart:convert';
import 'dart:io';

import 'package:flutter_test/flutter_test.dart';
import 'package:kotoba_companion/connect/models.dart';
import 'package:kotoba_companion/protocol/book_text.dart';
import 'package:kotoba_companion/protocol/bookmark.dart';
import 'package:kotoba_companion/protocol/bundle.dart';
import 'package:kotoba_companion/protocol/learning.dart';
import 'package:kotoba_companion/protocol/models.dart';
import 'package:kotoba_companion/protocol/text_models.dart';

dynamic _load(String name) =>
    jsonDecode(File('test/fixtures/api/$name.json').readAsStringSync());

Map<String, dynamic> _object(String name) =>
    _load(name) as Map<String, dynamic>;

Map<String, dynamic> _first(String name) =>
    (_load(name) as List).first as Map<String, dynamic>;

/// Compares what the phone made of [json] with the fields it came from. A
/// field that isn't in [json] fails, also where the phone's value is null.
void _same(Map<String, dynamic> json, Map<String, Object?> parsed) {
  for (final MapEntry(key: field, value: value) in parsed.entries) {
    expect(json, contains(field));
    expect(json[field], isNotNull, reason: '$field has no example value');
    expect(value, json[field], reason: field);
  }
}

void main() {
  test('a book', () {
    final j = _first('docs');
    final d = DocSummary.fromJson(j);
    _same(j, {
      'id': d.id,
      'title': d.title,
      'filename': d.filename,
      'format': d.format,
      'status': d.status,
      'has_cover': d.hasCover,
      'error': d.error,
      'created_at': d.createdAt,
      'position_sentence_id': d.positionSentenceId,
      'position_offset_s': d.positionOffsetS,
      'start_sentence_id': d.startSentenceId,
      'start_chapter_id': d.startChapterId,
      'last_active_at': d.lastActiveAt,
      'reading_progress': d.readingProgress,
      'finished': d.finished,
      'engine_id': d.engineId,
      'voice_id': d.voiceId,
      'author': d.author,
      'series': d.series,
      'series_index': d.seriesIndex,
      'total_words': d.totalWords,
      'speed': d.speed,
      'language': d.language,
      'audio_mode': d.audioMode,
      'prepared_at': d.preparedAt,
      'text_version': d.textVersion,
    });
    // The two that are off are on by default in the api.
    expect(d.skips, 'skip_captions,skip_footnotes,skip_tables');
    expect(j['skip_front_matter'], isFalse);
    expect(j['skip_references'], isFalse);
  });

  test('a collection', () {
    final j = _first('collections');
    final c = PhoneCollection.fromJson(j);
    _same(j, {
      'id': c.id,
      'name': c.name,
      'document_ids': [...c.bookIds],
    });
  });

  test('a bookmark', () {
    final j = _first('bookmarks');
    final b = PhoneBookmark.fromApi(j);
    _same(j, {
      'id': b.id,
      'document_id': b.docId,
      'sentence_id': b.sentenceId,
      'end_sentence_id': b.endSentenceId,
      'offset_s': b.offsetS,
      'quote': b.quote,
      'chapter_title': b.chapterTitle,
      'note': b.note,
      'lost': b.lost,
      'created_at': b.createdAt,
      'updated_at': b.updatedAt,
      'deleted_at': b.deletedAt,
      'synced_at': b.syncedAt,
    });
  });

  test('exports and jobs', () {
    final j = _first('exports');
    final e = ExportItem.fromJson(j);
    _same(j, {
      'job_id': e.jobId,
      'status': e.status,
      'progress': e.progress,
      'message': e.message,
      'format': e.format,
      'size_bytes': e.sizeBytes,
      'filename': e.filename,
      'created_at': e.createdAt,
      'finished_at': e.finishedAt,
      'delivered_at': e.deliveredAt,
      'chapter_ids': e.chapterIds,
      'chapters_label': e.chapters,
      'outdated': e.outdated,
    });
    // Its default on the phone is true: only a field that is there says no.
    expect(j, contains('file_present'));
    expect(
      ExportItem.fromJson({...j, 'file_present': false}).filePresent,
      isFalse,
    );
    expect(e.stage, 'encoding');

    final jobJson = _object('job');
    final job = JobInfo.fromJson(jobJson);
    _same(jobJson, {
      'id': job.id,
      'doc_id': job.docId,
      'status': job.status,
      'progress': job.progress,
      'message': job.message,
    });

    // `KotobaApi.startExport` reads only this one.
    expect(_object('export_started')['job_id'], isA<String>());
  });

  test("an export's timeline", () {
    final j = _object('timeline');
    final t = Timeline.fromJson(j);
    _same(j, {
      'export_id': t.exportId,
      'doc_id': t.docId,
      'duration_ms': t.durationMs,
    });
    final chapter = t.chapters.single, segment = t.segments.single;
    _same((j['chapters'] as List).single as Map<String, dynamic>, {
      'title': chapter.title,
      'start_ms': chapter.startMs,
      'end_ms': chapter.endMs,
    });
    _same((j['segments'] as List).single as Map<String, dynamic>, {
      'chunk_id': segment.chunkId,
      'sentence_id': segment.sentenceId,
      'sentence_ids': segment.sentenceIds,
      'start_ms': segment.startMs,
      'end_ms': segment.endMs,
    });
  });

  test("the computer's queue", () {
    final j = _object('generation');
    final q = DesktopQueue.fromJson(j);
    _same(j, {'paused': q.paused, 'downloads_paused': q.downloadsPaused});
    final item = q.items.single;
    _same((j['items'] as List).single as Map<String, dynamic>, {
      'doc_id': item.docId,
      'title': item.title,
      'position': item.position,
      'state': item.state,
      'total': item.total,
      'ready': item.ready,
      'failed': item.failed,
      'eta_s': item.etaS,
      'waits_for_voice': item.waitsForVoice,
    });
  });

  test('how far a book is prepared', () {
    final j = _object('synthesis');
    final p = SynthesisProgress.fromJson(j);
    _same(j, {
      'total': p.total,
      'failed': p.failed,
      'pending': p.pending,
      'synthesizing': p.synthesizing,
    });
    expect(p.ready, (j['ready'] as int) + (j['degraded'] as int));
    expect(_object('durations')['durations'], [isA<double>()]);
  });

  test('voice models, engines and voices', () {
    final modelJson = _first('models');
    final m = VoiceModel.fromJson(modelJson);
    _same(modelJson, {
      'id': m.id,
      'display_name': m.displayName,
      'state': m.state,
      'speed_x': m.speedX,
      'languages': m.languages,
    });

    final j = _first('engines');
    final e = EngineInfo.fromJson(j);
    _same(j, {'id': e.id, 'default_voice': e.defaultVoice});
    // The first voice is a mix that isn't installed, which can't read a book.
    expect(j['voices'], hasLength(2));
    final v = e.voices.single;
    _same((j['voices'] as List).last as Map<String, dynamic>, {
      'id': v.id,
      'name': v.name,
      'description': v.description,
      'language': v.language,
      'language_label': v.languageLabel,
    });
  });

  test('settings', () {
    // Read by AppState under these names.
    final j = _object('settings');
    expect(j['auto_rewind'], isA<bool>());
    expect(j['start_at_body'], isA<bool>());
    expect(j['skip_back_s'], isA<int>());
    expect(j['skip_forward_s'], isA<int>());
  });

  test("a book's parts", () {
    final j =
        (_object('chunks')['chunks'] as List).single as Map<String, dynamic>;
    final t = TextChunk.fromJson(j);
    _same(j, {
      'id': t.id,
      'index': t.index,
      'text': t.text,
      'sentence_ids': t.sentenceIds,
      'is_heading': t.isHeading,
      'chapter_id': t.chapterId,
      'char_start': t.charStart,
      'char_end': t.charEnd,
      'skipped': t.skipped,
    });
    final s = StreamChunk.fromJson(j);
    _same(j, {
      'id': s.id,
      'index': s.index,
      'sentence_ids': s.sentenceIds,
      'chapter_id': s.chapterId,
      'skipped': s.skipped,
    });
    expect(s.textLength, (j['text'] as String).length);
  });

  test("a book's text", () {
    final j = _object('text');
    final t = BookText.fromTextJson(j);
    final chapter = t.chapters.single;
    _same((j['chapters'] as List).single as Map<String, dynamic>, {
      'id': chapter.id,
      'title': chapter.title,
      'level': chapter.level,
    });
    expect(chapter.hasContent, isTrue);

    final block = (j['blocks'] as List).first as Map<String, dynamic>;
    final sentence =
        (block['sentences'] as List).single as Map<String, dynamic>;
    final range = t.sentences[sentence['id']]!;
    _same(sentence, {'char_start': range.start, 'char_end': range.end});

    final image = t.images.single;
    expect(block['image_path'], 'images/${image.name}');
    _same(block, {
      'char_start': image.charStart,
      'alt': image.alt,
      'width': image.width,
      'height': image.height,
    });

    final at = block['char_start'] as int;
    expect(
      [for (final e in t.emphasis) (e.start - at, e.end - at, e.text, e.bold)],
      [(1, 3, 'bc', false), (4, 6, 'ef', true)],
    );
  });

  test("a part's word timings", () {
    final j = _object('timings');
    final w = ChunkWord.listFromJson(j).single;
    _same((j['words'] as List).single as Map<String, dynamic>, {
      's': w.startS,
      'e': w.endS,
      'char_start': w.charStart,
      'char_end': w.charEnd,
    });
  });

  test('many parts in one download', () {
    final parser = BundleParser();
    final parts = parser.add(
      base64Decode(_object('bundle')['base64'] as String),
    );
    parser.close();
    expect(
      [for (final p in parts) (p.id, p.status, p.error)],
      [
        ('c1', 'ready', null),
        ('c2', 'pending', null),
        ('c3', 'failed', 'error-c3'),
      ],
    );
    expect(utf8.decode(parts.first.audio!), 'sound');
    expect(parts.first.meta, _object('timings'));
  });

  test("the computer's player and its commands", () {
    final events = (_load('remote') as List).cast<Map<String, dynamic>>();
    // The names `ConnectService` listens for.
    expect(
      [for (final e in events) e['event']],
      ['desktop_now_playing', 'command'],
    );
    final playing = events[0]['data'] as Map<String, dynamic>;
    final s = PlaybackState.fromJson(playing)!;
    _same(playing, {
      'doc_id': s.docId,
      'export_id': s.exportId,
      'title': s.title,
      'chapter_title': s.chapterTitle,
      'playing': s.playing,
      'position_ms': s.positionMs,
      'duration_ms': s.durationMs,
      'speed': s.speed,
      'sentence_id': s.sentenceId,
      'offset_s': s.offsetS,
      'device_name': s.deviceName,
    });
    final command = events[1]['data'] as Map<String, dynamic>;
    final c = RemoteCommand.fromJson(command)!;
    _same(command, {
      'id': c.id,
      'action': c.action.name,
      'position_ms': c.positionMs,
      'delta_ms': c.deltaMs,
      'delta': c.delta,
      'speed': c.speed,
      'doc_id': c.docId,
      'sentence_id': c.sentenceId,
      'offset_s': c.offsetS,
      'autoplay': c.autoplay,
    });
  });

  test('adding a book to learn with', () {
    final j = _object('reference');
    final r = ReferenceState.fromJson(j)!;
    _same(j, {
      'document_id': r.docId,
      'language': r.language,
      'status': r.status.name,
    });
    // Empty for a finished machine translation, but by these names.
    expect(
      j.keys,
      containsAll([
        'stage',
        'pct',
        'error',
        'covered',
        'reference_document_id',
        'reference_title',
      ]),
    );
    expect(j['kind'], 'translation');
    expect(r.machine, isTrue);

    final models = [
      for (final m in _load('learning_models') as List)
        LearningAsset.fromJson(m as Map<String, dynamic>),
    ];
    // By these names the page says what is downloaded first.
    expect(models.map((m) => m.id), containsAll(['matcher', 'translator']));
    final mj = _first('learning_models');
    _same(mj, {
      'id': models.first.id,
      'downloaded': models.first.downloaded,
      'size_mb': models.first.sizeMb,
      'license': models.first.license,
    });

    final dj = _object('dictionary');
    final d = DictionaryChoice.fromJson(dj);
    _same(dj, {
      'language': d.language,
      'installed': d.installed,
      'name': d.name,
      'size_mb': d.sizeMb,
    });
    // What KotobaApi.dictionaryProgress reads.
    expect(
      _first('dictionaries').keys,
      containsAll(['learning', 'reading', 'installed', 'progress', 'error']),
    );
  });

  test('language learning', () {
    final ref = ReferenceText.fromJson(_object('reference_text'));
    expect((ref.machine, ref.language), (true, 'en'));
    expect(ref.matches.single.sentences, ['s1']);
    expect(ref.matches.single.text, 'Learning Chinese.');
    final again = ReferenceText.fromJson(ref.toJson());
    expect(again.matches.single.text, 'Learning Chinese.');

    // An edition whose gap a machine filled in; "no counterpart" isn't one.
    // Saved by an older version: nobody knows, so nothing is said.
    final old = ReferenceText.fromJson(const {
      'kind': 'edition',
      'matches': [
        [
          ['s1'],
          <String>[],
          'By a person.',
          null,
        ],
      ],
    });
    expect(old.isMachines('s1'), isFalse);
    final edition = ReferenceText.fromJson(const {
      'kind': 'edition',
      'language': 'en',
      'matches': [
        [
          ['s1'],
          ['r1'],
          'By a person.',
          0.9,
        ],
        [
          ['s2'],
          <String>[],
          'By a machine.',
          1.0,
        ],
        [
          ['s3'],
          <String>[],
          '',
          null,
        ],
        // Marked by hand as missing, then translated.
        [
          ['s4'],
          <String>[],
          'By a machine, too.',
          null,
        ],
      ],
    });
    for (final r in [edition, ReferenceText.fromJson(edition.toJson())]) {
      expect(
        [
          for (final s in ['s1', 's2', 's3', 's4']) r.isMachines(s),
        ],
        [false, true, false, true],
      );
    }

    final words = chapterWordsFromJson(_object('chapter_words'))['s1']!;
    expect(
      [for (final t in words) (t.start, t.end, t.lemma, t.reading)],
      [(0, 2, '学习', 'xuéxí'), (2, 4, '中文', 'zhōngwén')],
    );
    expect(tokenAt(words, 1)!.lemma, '学习');
    expect(tokenAt(words, 4), isNull);

    final found = WordLookup.fromJson(_object('word_lookup'));
    expect(found.dictionaryInstalled, isTrue);
    expect(found.saved!.known, isTrue);
    expect(found.entries.single.kind, 'verb');
    expect(found.short(), 'to learn, study');
    DictionaryEntry said(String word, List<String> brief) =>
        DictionaryEntry(word, null, null, brief, brief: brief);
    expect(
      found.short([
        said('ser', ['to be']),
        said('era', ['age']),
      ]),
      'to be',
    );
    expect(
      found.short([
        said('cinco', ['five']),
        said('cinco', ['five']),
      ]),
      'five',
    );

    final j = _first('words');
    final w = SavedWord.fromJson(j);
    expect(w.toJson(), {for (final k in w.toJson().keys) k: j[k]});
    expect(w.toJson().values, isNot(contains(null)));
  });
}
