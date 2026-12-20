# 44. Phone voice: Android's own speech, played as files

Date: 2026-12-20

## Status

Accepted

## Summary

The phone can read a book with Android's text-to-speech when there is no
prepared audio. Android writes each sentence to a file, and the normal player
plays it.

## Context

The phone is used without the computer most of the time, but could only play
audio the computer had made (#97). Android has offline voices that start at
once. Its API either speaks by itself (`speak`) or writes a file
(`synthesizeToFile`).

## Decision

- **Files, not `speak`.** Seeking, speed, the sleep timer, the lock screen,
  Bluetooth and calls then keep working as they are. `PhoneVoiceSource` hands
  the stream player parts of the book as it already gets them from the disk
  or the computer.
- **Sentence by sentence.** Each sentence is its own file, joined into one
  part. So the start of every sentence is exact with any engine, and one
  failed sentence can be tried again alone.
- **Android's own API over a small channel** (`PhoneVoice.kt`), without a
  plugin: it needs word places, voice details and an engine that outlives the
  activity.
- **The phone voice starts by itself but never stops by itself.** When
  prepared audio is back the player offers it.
- **Places are sentences.** The phone voice saves the sentence with offset 0,
  which every client already reads as the start of that sentence. Seconds
  mean something else in another voice.
- **Only voices that work offline.** The others send the text to a server.
  They are left out of the list and refused when speaking.
- **The text of every book is kept on the phone** (`<app data>/texts`), brought
  up to date whenever the Library loads. It is a copy apart from the text of
  downloaded books, which has to match their audio.

## Consequences

- Measured on an Android 15 emulator with Google's engine: about 40 times
  faster than real time, and about 0.6 s from Play to sound.
- When writing to a file, Android 15 passes word places on as (frame, start,
  end) instead of (start, end, frame). `spokenRanges` reads both.
- An engine that doesn't report words gets sentence highlighting only.
- The lengths in the player are estimates until a part has been read, as with
  streaming. The measured speaking rate of a voice is remembered, so they
  hardly move the next time.
- Downloaded M4B and MP3 files always play as they are.
