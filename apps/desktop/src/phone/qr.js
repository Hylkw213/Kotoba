// The pairing QR: the v2 kotoba-pair: URI of the plan's transport spec (no
// hosts/port: the desktop dials the phone) and a PNG data URL of it. No
// `electron` import.
"use strict";

function pairingUri({ desktopId, name, fingerprint, code }) {
  return `kotoba-pair:?v=2&id=${desktopId}&name=${encodeURIComponent(name)}&fp=${fingerprint}&code=${code}`;
}

async function createQr(info, { toDataURL = (text, opts) => require("qrcode").toDataURL(text, opts) } = {}) {
  const uri = pairingUri(info);
  const qrDataUrl = await toDataURL(uri, { errorCorrectionLevel: "M", margin: 2, width: 320 });
  return { uri, qrDataUrl };
}

module.exports = { pairingUri, createQr };
