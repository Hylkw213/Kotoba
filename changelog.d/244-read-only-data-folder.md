- **A data folder Kotoba can't write to is said so**: when it is read-only
  (a read-only disk, or one Linux made read-only after an error) or belongs
  to another user, the start screen says "Kotoba can't write to its data
  folder" with what to check, instead of starting as if all were well. If it
  happens while Kotoba runs, the player and the Queue page say so, and a
  setting or an upload gives the same text instead of "Internal Server
  Error". Preparing waits instead of retrying hundreds of times a second,
  and a failure that repeats is logged once a minute. (#244)
- **The logs stay small**: past 20 MB, `api.log` (and each engine's log)
  starts again, keeping the output before it in `api.log.1`. (#244)
