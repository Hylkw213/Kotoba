- **Setup checks for free space before downloading**: setting up the speech
  engine's runtime (about 9 GB for an AMD graphics card) now first checks
  that the disk has room for it, and stops right away if it doesn't, instead
  of downloading for minutes and then failing. (#253)
