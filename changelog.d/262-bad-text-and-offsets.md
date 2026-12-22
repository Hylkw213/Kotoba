- **Broken text and impossible positions are turned away with a clear
  error**: a request holding a lone surrogate (half of a UTF-16 character)
  in any text field gave a 500 Internal Server Error and saved nothing. It
  is now a 422 that says what is wrong. A reading position, bookmark or
  now-playing offset that isn't a number from zero up (NaN, Infinity or
  below zero) is now refused too. Before, a NaN gave a 500, and an
  Infinity was saved and read back as null. (#262)
