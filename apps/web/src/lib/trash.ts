/** Mirrors `apps/api/app/services/trash.py::TRASH_RETENTION_DAYS` -- the
 * actual purge deadline is enforced server-side; this is only used
 * client-side for the "N days left" display in `Trash.tsx`. */
export const TRASH_RETENTION_DAYS = 7;
