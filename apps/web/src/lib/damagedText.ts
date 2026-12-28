/** What the reader and the library say about a book whose text is a bad scan
 * (`Document.text_damaged`), and the books it needn't be said of again. */
export const DAMAGED_TEXT =
  "This book looks like a bad scan. Words may be cut in two or missing. A better copy of the book will read better.";

const key = (docId: string) => `reader.damagedText.${docId}`;

export function damagedTextDismissed(docId: string): boolean {
  try {
    return localStorage.getItem(key(docId)) === "1";
  } catch {
    return false;
  }
}

export function dismissDamagedText(docId: string): void {
  try {
    localStorage.setItem(key(docId), "1");
  } catch {
    // Blocked storage: it is back the next time the book is opened.
  }
}
