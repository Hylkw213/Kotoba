# Proof of concept: an always-on server for the phone

Issue [#166](https://github.com/Hylkw213/Kotoba/issues/166). Kotoba runs on a
machine at home that is always on, and the phone pairs with that instead of
with the desktop app. This lives on the branch `poc-server-166` and isn't
merged: it is there to be used for a week or more, to find out whether the
real feature is worth building.

It is the normal Docker setup (api and Kokoro) plus one small container: the
desktop app's phone service, without the desktop app.

## Before you start

- The phone pairs with **one computer at a time**. Pairing with the server
  replaces the desktop, and positions and bookmarks that haven't synced yet
  are lost. Open the phone app next to the running desktop app first, and let
  it sync.
- The server starts with its **own, empty library**. It never touches the
  desktop app's library.
- The machine needs Docker with the compose plugin, Linux, and a place on the
  same home network as the phone.
- Don't run it next to the normal `just up` stack: both use port 8000 (or set
  another one, below).

## Set it up

```bash
git clone -b poc-server-166 https://github.com/Hylkw213/Kotoba.git
cd Kotoba
sudo systemctl enable --now docker   # so it starts at boot
./scripts/server.sh up               # an AMD GPU is used when there is one
```

Then, on the phone (on the same Wi-Fi), open Kotoba, choose **Pair with a
computer or server**, and tap the server's name. No code, terminal or desktop
app is needed. The phone app has to be built from this branch.

**Pair right after installing.** A server without a phone goes to the first
phone on the network that taps it. After that it is closed. To add another
phone, choose **Let another phone pair** in Settings on a paired phone; that
lets one phone in, for 5 minutes. A server whose last phone is removed is open
again.

The phone tells the server when it leaves: with **Forget** in Settings, or by
pairing with another computer or server. That only works while the server is
in reach. If it wasn't, or the phone is lost, or the app was removed or its
data cleared, the server still counts that phone and stays closed. Then run
`./scripts/server.sh phones` and `unpair ID`.

After this it starts with the machine, and the phone finds it by
itself. The first book needs the internet once, to download the voice.

Settings go in `.env`; run `up` again after a change:

| Setting | |
| --- | --- |
| `KOTOBA_SERVER_NAME=Shelf` | The name the phone shows (default: the machine's host name) |
| `KOTOBA_SERVER_PORT=8000` | The web interface's port, when something else uses 8000 |
| `KOTOBA_SERVER_DATA=/path` | Where everything is kept (default: `./server-data`) |
| `KOTOBA_SERVER_ENGINES=4` | With a GPU: prepare a book with this many engines at once (default: 1). Each takes about 1.5 GB of RAM and 1 to 2 GB of the card's memory |
| `KOTOBA_SERVER_CPU=1` | Leave the GPU alone |

## Use it

| Command | |
| --- | --- |
| `./scripts/server.sh pair` | A QR code instead of tapping, valid once, for 5 minutes |
| `./scripts/server.sh phones` | Paired phones, and whether they're connected |
| `./scripts/server.sh unpair ID` | Remove a phone |
| `./scripts/server.sh stats` | Connections per day, memory, disk |
| `./scripts/server.sh logs` | The logs |
| `./scripts/server.sh backup` | Back up the library to `server-data/backups/` (`--audio`: with the prepared audio) |
| `./scripts/server.sh restore FILE.zip` | Replace the library with a backup's |
| `git pull && ./scripts/server.sh up` | Update |
| `./scripts/server.sh down` | Stop; `up` starts it again with everything kept |

Books, audio, pairings and the connection log are in `server-data/`. Removing
that folder starts over, and every phone has to pair again.

The web interface answers only on the server itself. From another computer,
use an SSH tunnel and open <http://localhost:8000>:

```bash
ssh -L 8000:127.0.0.1:8000 your-server
```

You need it for voice models, the Trash and other settings the phone doesn't
have.

### Adding books

From the phone, by uploading them in the web interface, or by putting them in
`server-data/home/Books` on the server (over SSH or a network share). That
folder is looked through every 5 minutes, but not while something in it changed
in the last minute, so a book that is still being copied isn't added half.

### Moving your library from the desktop app

In the desktop app: Settings > Backup, then on the server:

```bash
./scripts/server.sh restore kotoba-backup.zip
```

It says what is in the backup and asks before it replaces anything. Books,
positions, bookmarks and your own voices come along, and the library folder's
books when the backup has them. The two libraries are separate after that:
nothing is kept in sync between them.

## How it works

- `compose.server.yml` goes on top of `docker-compose.yml`: everything
  restarts by itself, the library goes to `server-data/`, and the api no
  longer sees your home folder.
- `apps/desktop/scripts/phone-server.js` runs `PhoneService` under plain
  Node. It uses the host's network, because it searches the home network for
  the phone. It opens no port; `pair` and `phones` reach it over a unix socket
  in its private data folder.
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

`apps/mobile/tool/e2e_server.dart` plays the phone. With it, these work: pairing,
adding a book, preparing, exporting and downloading it, reconnecting after the
server restarts, and syncing a position and a bookmark. Not tried yet: a real
phone over Wi-Fi, real Docker, starting at boot, and days of use.
