# Proof of concept: an always-on server for the phone

Issue [#166](https://github.com/Hylkw213/Kotoba/issues/166). Kotoba runs on a
machine at home that is always on, and the phone connects to that instead of
with the desktop app. This lives on the branch `poc-server-166` and isn't
merged: it is there to be used for a week or more, to find out whether the
real feature is worth building.

It is the normal Docker setup (api and Kokoro) plus one small container that
phones and browsers connect to.

## Before you start

- The phone uses **one computer or server at a time**. Signing in on the server
  replaces the desktop, and positions and bookmarks that haven't synced yet
  are lost. Open the phone app next to the running desktop app first, and let
  it sync.
- The server starts with its **own, empty library**. It never touches the
  desktop app's library.
- The machine needs Docker with the compose plugin, Linux, and a place on the
  same home network as the phone.
- Don't run it next to the normal `just up` stack: both use port 8000 (or set
  another one, below).
- Everyone who signs in shares one library, with the same positions and
  bookmarks: there are no user accounts.

## Set it up

```bash
git clone -b poc-server-166 https://github.com/Hylkw213/Kotoba.git
cd Kotoba
sudo systemctl enable --now docker   # so it starts at boot
./scripts/server.sh up               # an AMD GPU is used when there is one
```

It prints the server's address and a code. Open the address in a browser
(`http://192.168.1.20:4780`), enter the code and choose a password. The code is
there so that nobody else on your network can do this before you.
`./scripts/server.sh password` does the same from the terminal.

**The phone:** open Kotoba, choose **Connect to a computer or server**, tap the
server and enter the password. If it isn't in the list, scan the code in the web
interface (Settings > Server), or choose **Enter an address instead**. The phone
app has to be built from this branch.

A firewall on the server has to allow port 4780 (TCP, browsers) and 47800 (TCP
for phones, UDP for being found). With ufw, for the home network only:

```bash
sudo ufw allow from 192.168.1.0/24 to any port 4780 proto tcp
sudo ufw allow from 192.168.1.0/24 to any port 47800
```

After this it starts with the machine. The first book needs the internet once,
to download the voice.

Settings go in `.env`; run `up` again after a change:

| Setting | |
| --- | --- |
| `KOTOBA_SERVER_NAME=Shelf` | The name phones and browsers show (default: the machine's host name) |
| `KOTOBA_WEB_PORT=4780` | The web interface's port |
| `KOTOBA_PHONE_PORT=47800` | The port phones connect to. With another one, type the address with the port: the phone doesn't find it by itself |
| `KOTOBA_SERVER_PORT=8000` | The api's port, on the server itself only |
| `KOTOBA_SERVER_DATA=/path` | Where everything is kept (default: `./server-data`) |
| `KOTOBA_PUBLIC_URL`, `KOTOBA_TRUSTED_PROXY` | Behind a reverse proxy, below |
| `KOTOBA_SERVER_ENGINES=4` | With a GPU: prepare a book with this many engines at once (default: 1). Each takes about 1.5 GB of RAM and 1 to 2 GB of the card's memory |
| `KOTOBA_SERVER_CPU=1` | Leave the GPU alone |

### With ready-made images

`deploy/compose.yml` and `deploy/env.example` (saved as `.env`) are all it takes,
without the source: `mkdir -p data/home/Books && docker compose up -d` (made by
Docker, the books folder would be root's), and `docker compose logs server` for
the address and the code. Update with
`docker compose pull && docker compose up -d`. **The images aren't published
yet**: the workflow "Server images" does that, by hand.

## Use it

Nearly everything is in the web interface, under Settings:

- **Server**: the addresses, the phones and browsers that are signed in (and
  signing them out), the password, disk and memory, the logs, and new versions.
  It looks for one when you press the button, or weekly if you turn that on.
  It never installs one by itself.
- **Backup**: one is made every night at 3:00, and the last 7 are kept (both can
  be changed). Download, add, restore and delete backups. They are in
  `server-data/backups`, on the same disk as the library, so keep a copy
  somewhere else too. Signed-in phones and the password aren't in them.

And on the server:

| Command | |
| --- | --- |
| `./scripts/server.sh address` | The addresses, and the code when there is no password yet |
| `./scripts/server.sh password` | Set another password, also when you forgot it. Everyone who is signed in stays signed in |
| `./scripts/server.sh phones`, `signout ID` | The phones that are signed in; sign one out |
| `./scripts/server.sh stats` | Connections per day, memory, disk |
| `./scripts/server.sh logs` | The logs |
| `./scripts/server.sh backup` | Back up the library (`--audio`: with the prepared audio) |
| `./scripts/server.sh restore FILE.zip` | Replace the library with a backup's |
| `git pull && ./scripts/server.sh up` | Update |
| `./scripts/server.sh down` | Stop; `up` starts it again with everything kept |

Everything is in `server-data/`. Removing that folder starts over, and every
phone has to sign in again.

### HTTPS, with a reverse proxy

Without HTTPS, someone on your network could read the password when you sign in
from a browser. A reverse proxy such as Caddy, Traefik or Nginx adds it. Send it
to port 4780, and put in `.env`:

```bash
KOTOBA_PUBLIC_URL=https://kotoba.example.com
KOTOBA_TRUSTED_PROXY=172.18.0.2   # the proxy's address, when it isn't on this machine or runs in Docker
```

The second one makes the limit on wrong passwords count per visitor instead of
for everybody together. Phones don't go through the proxy: their connection is
always encrypted.

### Adding books

From the phone, by uploading them in the web interface, or by putting them in
`server-data/home/Books` on the server (over SSH or a network share). That
folder is looked through every 5 minutes, but not while something in it changed
in the last minute, so a book that is still being copied isn't added half.

### Moving your library from the desktop app

In the desktop app: Settings > Backup. Then in the server's web interface:
Settings > Backup > Add a backup, and **Restore** it. It says what is in the
backup and asks before it replaces anything. Books,
positions, bookmarks and your own voices come along, and the library folder's
books when the backup has them. The two libraries are separate after that:
nothing is kept in sync between them.

## How it works

- `compose.server.yml` goes on top of `docker-compose.yml`: everything
  restarts by itself, the library goes to `server-data/`, and the api no
  longer sees your home folder.
- `apps/desktop/scripts/phone-server.js` runs `PhoneService` under plain Node.
  Unlike the desktop app, which opens no port and connects out to the phone
  (ADR 32), it listens on port 47800 and phones connect to it
  (`src/phone/listener.js`). The connection is TLS. It uses the host's network,
  because a phone looks for it with a UDP broadcast.
- `src/server/web.js` serves the web interface on port 4780: the same page as
  the desktop app's, and the api for browsers that are signed in, without the
  routes that take a file path. A browser stays signed in until it wasn't used
  for 90 days.
- `src/server/backups.js` makes the nightly backups. To restore one, the api
  stops and Docker starts it again.
- The password (kept as a salted scrypt hash) is only used to sign in. A
  phone then gets a secret of its own, and remembers the server's certificate:
  another machine at the same address is refused. Ten wrong passwords from one
  address and it has to wait 15 minutes.
- The first time, the phone can't know the certificate yet. Someone on your
  network could pretend to be the server at that moment and get the password,
  so use one you don't use elsewhere.
- Only private addresses are served (home network, Tailscale), so forwarding
  the port in a router doesn't work, on purpose. Over a VPN: type the server's
  VPN address. The phone remembers both.
- The api and the engine still listen on `127.0.0.1` only.

## Measured so far

On 2026-12-27, one machine (Ryzen 7 7700, RX 7900 XT), 37 minutes of audio,
rootless Podman instead of Docker, with another program using about 7 cores for
at least part of the time. So these are on the low side:

| | Speed | Engine memory |
| --- | --- | --- |
| GPU, 1 engine | 5x real time | 1.6 GB RAM |
| GPU, 4 engines | 11x real time | 1.5 GB RAM each |
| CPU | roughly 3.7x real time (stopped at 96%) | 1 GB RAM |

The images take about 19 GB of disk with a GPU. Prepared audio is about 0.5 MB
a minute.

Also on 2026-12-27, `deploy/compose.yml` ran in Docker on a laptop (CPU only,
images built there: 6.4 GB on disk). In a browser: first visit, adding a book,
backing up, downloading that backup, and restoring it (Kotoba was back in 9
seconds). With `apps/mobile/tool/e2e_server.dart` playing the phone: signing in,
adding, preparing, exporting and downloading a book, signing out. Not tried yet:
a real phone over Wi-Fi, the AMD images in Docker, the "Server images" workflow,
a reverse proxy, starting at boot, and days of use.
