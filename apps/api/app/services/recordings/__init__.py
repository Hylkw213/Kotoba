"""Recordings: audiobooks read by a person, as one more voice of a book (ADR 63).

- `files`: what is in the audio files the user gave (length, chapters, tags).
- `hear`: a speech recognizer writes down what is said, and when.
- `match`: which part of the book each stretch of the recording is.
- `track`: the recording as Opus, cut without encoding it again.
- `transcript_book`: a recording without a book gets its text from what was heard.
- `work`: what runs in a process of its own: listening, and cutting the parts.
- `jobs`: runs all of it and keeps the book in step.

A recording's parts are saved like any voice's, in
`audio/recording/<voice id>/1.0/`, so the player, the phone and exports play
them without knowing. What they are made from stays in the book's `recording/`
folder: nothing can make a person read it again.
"""
