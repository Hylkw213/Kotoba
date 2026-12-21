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
- Don't run it next to the normal `just up` stack: both use port 8000.

## Set it up

```bash
git clone -b poc-server-166 https://github.com/Hylkw213/Kotoba.git
cd Kotoba
sudo systemctl enable --now docker   # so it starts at boot
./scripts/server.sh up               # an AMD GPU is used when there is one
./scripts/server.sh pair             # scan the QR code with the phone
```

That's all. After this it starts with the machine, and the phone finds it by
itself. The first book needs the internet once, to download the voice.

`KOTOBA_SERVER_NAME=Shelf` in `.env` sets the name the phone shows (default:
the machine's host name). `KOTOBA_SERVER_CPU=1 ./scripts/server.sh up` runs it
without the GPU, to compare.

## Use it

| Command | |
| --- | --- |
| `./scripts/server.sh pair` | A new QR code, valid once, for 5 minutes |
| `./scripts/server.sh phones` | Paired phones, and whether they're connected |
| `./scripts/server.sh unpair ID` | Remove a phone |
| `./scripts/server.sh stats` | Connections per day, memory, disk |
| `./scripts/server.sh logs` | The logs |
| `git pull && ./scripts/server.sh up` | Update |
| `./scripts/server.sh down` | Stop; `up` starts it again with everything kept |

Books, audio, pairings and the connection log are in `server-data/`. Removing
that folder starts over, and every phone has to pair again.

The web interface answers only on the server itself. From another computer,
use an SSH tunnel and open <http://localhost:8000>:

```bash
ssh -L 8000:127.0.0.1:8000 your-server
```

You need it for voice models, the Trash, backups and other settings the phone
doesn't have. The library folder in Settings doesn't work here: the server
can't see the machine's own folders. Add books from the phone, or upload them
in the web interface.

## How it works

- `compose.server.yml` goes on top of `docker-compose.yml`: everything
  restarts by itself, the library goes to `server-data/`, and the api no
  longer sees your home folder.
- `apps/desktop/scripts/phone-server.js` runs `PhoneService` under plain
  Node. It uses the host's network, because it searches the home network for
  the phone. It opens no port; `pair` and `phones` reach it over a unix socket
  in its private data folder.
- The api and the engine still listen on `127.0.0.1` only.
