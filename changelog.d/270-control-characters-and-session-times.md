- **Names with invisible characters and impossible listening times are
  turned away**: a collection, book title, author, series, bookmark note
  or voice name holding a control character (such as NUL) was saved and
  then shown blank. It is now refused with a clear error; tabs and line
  breaks still work. A listening session that ends before it starts, or
  is dated before 2000 or in the future (year 9999), is refused too
  instead of being counted in the stats. (#270)
