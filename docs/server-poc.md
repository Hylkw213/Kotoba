# Proof of concept: an always-on server for the phone

Issue [#166](https://github.com/Hylkw213/Kotoba/issues/166). Kotoba runs on a
machine at home that is always on, and the phone connects to that instead of
with the desktop app. This lives on the branch `poc-server-166` and isn't
merged: it is there to be used for a week or more, to find out whether the
real feature is worth building.

It is the normal Docker setup (api and Kokoro) plus one small container: the
desktop app's phone service, without the desktop app.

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

## Set it up

```bash
git clone -b poc-server-166 https://github.com/Hylkw213/Kotoba.git
cd Kotoba
sudo systemctl enable --now docker   # so it starts at boot
./scripts/server.sh up               # an AMD GPU is used when there is one
```

It asks you to choose a password, and prints the server's address. Then, on the
phone, open Kotoba, choose **Connect to a computer or server**, tap the server
and enter the password. If the server isn't in the list, choose **Enter an
address instead** and type the address. The phone app has to be built from this
branch.

A firewall on the server has to allow port 47800: TCP for the connection, UDP
for being found. With ufw, for the home network only:

```bash
sudo ufw allow from 192.168.1.0/24 to any port 47800
```

Every phone signs in the same way, as many as you like, and also one that was
signed out or where the app was installed again. **Sign out** in the phone's
Settings removes it from the server when that is in reach. For a lost phone,
use `phones` and `signout ID` below, and change the password if the phone's
user might know it.

After this it starts with the machine, and the phone finds it by
itself. The first book needs the internet once, to download the voice.

Settings go in `.env`; run `up` again after a change:

| Setting | |
| --- | --- |
| `KOTOBA_SERVER_NAME=Shelf` | The name the phone shows (default: the machine's host name) |
| `KOTOBA_SERVER_PORT=8000` | The web interface's port, when something else uses 8000 |
| `KOTOBA_PHONE_PORT=47800` | The port phones connect to. With another one, type the address with the port: the phone doesn't find it by itself |
| `KOTOBA_SERVER_DATA=/path` | Where everything is kept (default: `./server-data`) |
| `KOTOBA_SERVER_ENGINES=4` | With a GPU: prepare a book with this many engines at once (default: 1). Each takes about 1.5 GB of RAM and 1 to 2 GB of the card's memory |
| `KOTOBA_SERVER_CPU=1` | Leave the GPU alone |

## Use it

| Command | |
| --- | --- |
| `./scripts/server.sh password` | Change the password. Phones that are signed in stay signed in |
| `./scripts/server.sh address` | Where phones reach the server |
| `./scripts/server.sh phones` | The phones that are signed in, and whether they're connected |
| `./scripts/server.sh signout ID` | Sign a phone out |
| `./scripts/server.sh stats` | Connections per day, memory, disk |
| `./scripts/server.sh logs` | The logs |
| `./scripts/server.sh backup` | Back up the library to `server-data/backups/` (`--audio`: with the prepared audio) |
| `./scripts/server.sh restore FILE.zip` | Replace the library with a backup's |
| `git pull && ./scripts/server.sh up` | Update |
| `./scripts/server.sh down` | Stop; `up` starts it again with everything kept |

Books, audio, signed-in phones and the connection log are in `server-data/`. Removing
that folder starts over, and every phone has to sign in again.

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
- `apps/desktop/scripts/phone-server.js` runs `PhoneService` under plain Node.
  Unlike the desktop app, which opens no port and connects out to the phone
  (ADR 32), it listens on port 47800 and phones connect to it
  (`src/phone/listener.js`). The connection is TLS. It uses the host's network,
  because a phone looks for it with a UDP broadcast.
- The password (kept as a salted scrypt hash) is only used to sign in. The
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

`apps/mobile/tool/e2e_server.dart` plays the phone. With it, these worked
when phones still paired by a code: pairing, adding a book, preparing, exporting and downloading it, reconnecting after the
server restarts, and syncing a position and a bookmark. Not tried yet: a real
phone over Wi-Fi, real Docker, starting at boot, and days of use.
