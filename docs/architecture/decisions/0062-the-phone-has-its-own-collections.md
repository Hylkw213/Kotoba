# 62. The phone has its own collections

Date: 2027-01-01

## Status

Accepted. Amends 0049 (the computer's collections on the phone).

## Context

The phone showed the computer's collections and changed them live. That needed
the computer in reach, and arranging books on the phone rearranged the
computer's library. The user wants the phone's to be separate, with a way to
bring the computer's over; syncing two sets of edits is not worth its trouble.

## Decision

- **The phone's own file**, `<app data>/phone_collections.json`
  (`PhoneCollections`): names and the ids of the books in them. The phone never
  writes to the computer's collections, and reads them only for an import.
- **Import is asked for, and only adds.** In Manage collections, and offered
  after every book on the computer was sent to the phone. Collections match by
  name, by the api's rule (case and Unicode form don't matter; accents do). A
  match gets the books it lacks, the others are made in the computer's order.
  Importing twice changes nothing. There is no link to the computer's collection
  afterwards: renamed on the phone, the next import adds it again.
- **A book is its document id.** It is the same whether the book is on the phone
  or only on the computer, and random, so unique over computers (the phone pairs
  with one at a time, and its Library keeps books of an earlier one). The
  phone's own books have `phone-` ids. Ids that no list knows are kept and not
  shown: a book that comes back is in its collections again.
- **Taken over once.** With no `phone_collections.json` yet, what the phone had
  cached of the computer's collections becomes its own. The file is then
  written, also when empty, so this never happens again, not even when the file
  is damaged (kept as `.bad`). When it can't be written then (a full phone), the
  old listing stays, not replaced by a newer one, until it can.

## Consequences

- The two sets drift apart; that is the point.
- Two collections of the computer with one name (from before it refused that)
  become one on the phone.
- A book added on the phone and then sent to the computer is two books (0045);
  only the phone's copy is in the phone's collections.
- The desktop keeps its routes for changing collections, for older phone apps.
