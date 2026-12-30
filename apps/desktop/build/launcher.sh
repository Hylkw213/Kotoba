#!/bin/sh
# What `kotoba-audiobooks` is in the Linux packages: it starts Electron
# (kotoba-audiobooks-app, next to it) and, at the same moment, the Python of
# the api, which then loads its code while Electron does (ADR 0057). It does
# nothing else yet: src/earlyapi.js tells it what to run, or it goes away.
# Whatever is missing here, the app opens all the same and starts the api
# itself. Only what the shell has built in: every program it ran would cost
# the time this is meant to save.

self=$0
[ -L "$self" ] && self=$(readlink -f "$self")
here=${self%/*}

data=${XDG_DATA_HOME:-$HOME/.local/share}/kotoba
run=$data/run
[ -n "$XDG_RUNTIME_DIR" ] && run=$XDG_RUNTIME_DIR/kotoba
python=
# Written by the app at every good start.
[ -r "$data/runtime/last-python" ] && read -r python <"$data/runtime/last-python"

# With an api.sock Kotoba is open already: this start only hands over a file.
if [ -n "$python" ] && [ -x "$python" ] && [ -d "$run" ] && [ ! -e "$run/api.sock" ]; then
    # $$ stays this process's id when it becomes Electron.
    KOTOBA_EARLY_API=$run/early-$$.sock
    (
        unset PYTHONHOME PYTHONSTARTUP VIRTUAL_ENV PYTHONNOUSERSITE
        export PYTHONUTF8=1 PYTHONPATH="$here/resources/resources/python"
        exec "$python" -m app.serve --wait "$KOTOBA_EARLY_API" </dev/null >/dev/null 2>&1
    ) &
    KOTOBA_EARLY_API_PID=$!
    KOTOBA_EARLY_API_PYTHON=$python
    export KOTOBA_EARLY_API KOTOBA_EARLY_API_PID KOTOBA_EARLY_API_PYTHON
fi

exec "$here/kotoba-audiobooks-app" "$@"
