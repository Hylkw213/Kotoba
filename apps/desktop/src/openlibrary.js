// Settings > Library folder > "Open folder". The renderer sends no path (as
// for the log folder, openlogs.js): the folder is the one the api has saved.
"use strict";

const path = require("node:path");

// Resolves to "" on success, else a short error message to show.
async function openLibraryFolder({ senderUrl, appUrl, isAppUrl, getSettings, isDirectory, openPath, homeDir }) {
  if (!isAppUrl(senderUrl, appUrl)) return "not allowed";
  const { status, body } = await getSettings();
  let folder = status === 200 ? body.library_folder_path : null;
  if (!folder) return "No library folder is set.";
  if (/^~($|[\\/])/.test(folder)) folder = path.join(homeDir, folder.slice(1));
  // openPath starts whatever a path is; only ever a folder here.
  if (!(await isDirectory(folder))) return `${folder} isn't there.`;
  return (await openPath(folder)) || "";
}

module.exports = { openLibraryFolder };
