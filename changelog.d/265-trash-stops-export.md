- **Moving a book to the Trash stops its export**: an export that was still
  running kept the engine preparing the whole book while it sat in the Trash,
  and an export interrupted by a shutdown started again on the next start.
  Both are now cancelled when the book is trashed; finished exports stay.
  (#265)
