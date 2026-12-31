// Is there really no network, before setup says so? Chromium's answer
// (Electron's net.isOnline()) comes from the network adapters it can see. It
// can say "offline" where downloads work: seen in a VM whose only visible
// adapter was the loopback one. Setup then refused to download anything,
// also the packages of an update that had just been installed. So only "online"
// is taken at its word; "offline" is checked by asking the download servers.

const URLS = ["https://pypi.org/simple/pip/", "https://huggingface.co/robots.txt"];

// True when Chromium says so, or one of the servers answers (whatever it
// says). `fetches`: Node's fetch goes out as uv does, Electron's knows the
// system's proxy.
async function reallyOnline({ isOnline, fetches, urls = URLS, timeoutMs = 5000 }) {
  if (isOnline()) return true;
  const stop = new AbortController();
  const timer = setTimeout(() => stop.abort(), timeoutMs);
  const gaveUp = new Promise((_, reject) => stop.signal.addEventListener("abort", () => reject(new Error("no answer"))));
  gaveUp.catch(() => {});
  try {
    const asks = fetches.flatMap((f) => urls.map(async (url) => f(url, { method: "HEAD", signal: stop.signal })));
    await Promise.race([Promise.any(asks), gaveUp]);
    return true;
  } catch {
    return false;
  } finally {
    clearTimeout(timer);
    stop.abort();
  }
}

module.exports = { reallyOnline };
