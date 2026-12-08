#!/usr/bin/env bash
# Creates the phone app's release signing key, once, and wires it up for
# local builds (apps/mobile/android/key.properties, gitignored).
#
# Every APK anyone installs must be signed with this one key: Android
# refuses an update signed with a different one, so losing it means every
# user has to uninstall (losing their downloads) and reinstall. Back up the
# keystore AND its password somewhere other than this laptop.
#
# Usage: scripts/mobile-keystore.sh [keystore-path]
#   default path: ~/.local/share/kotoba-signing/kotoba-release.jks
# Afterwards it prints the `gh secret set` commands that give CI
# (.github/workflows/package.yml) the same key.
set -euo pipefail
ROOT=$(cd "$(dirname "$0")/.." && pwd)
STORE=${1:-${XDG_DATA_HOME:-$HOME/.local/share}/kotoba-signing/kotoba-release.jks}
ALIAS=kotoba
PROPS="$ROOT/apps/mobile/android/key.properties"

command -v keytool >/dev/null || { echo "keytool not found (install a JDK, e.g. jdk17-openjdk)" >&2; exit 1; }
[ -e "$STORE" ] && { echo "$STORE already exists; refusing to overwrite a signing key." >&2; exit 1; }
[ -e "$PROPS" ] && { echo "$PROPS already exists; remove it first if you really mean to replace it." >&2; exit 1; }

read -rsp "Keystore password (min 6 chars): " PASS; echo
read -rsp "Again: " PASS2; echo
[ "$PASS" = "$PASS2" ] || { echo "Passwords differ." >&2; exit 1; }
[ ${#PASS} -ge 6 ] || { echo "Too short." >&2; exit 1; }

mkdir -p "$(dirname "$STORE")"
chmod 700 "$(dirname "$STORE")"
# PKCS12 has one password for store and key; 10000 days ~ 27 years.
keytool -genkeypair -v -storetype PKCS12 -keystore "$STORE" -alias "$ALIAS" \
  -keyalg RSA -keysize 4096 -validity 10000 \
  -dname "CN=Kotoba" -storepass "$PASS" -keypass "$PASS" >/dev/null
chmod 600 "$STORE"

umask 077
cat > "$PROPS" <<PROPS
storeFile=$STORE
storePassword=$PASS
keyAlias=$ALIAS
keyPassword=$PASS
PROPS

echo
echo "Created $STORE and $PROPS."
echo "Certificate SHA-256:"
keytool -list -keystore "$STORE" -storepass "$PASS" -alias "$ALIAS" | sed -n 's/.*SHA-256)\{0,1\}: *//p'
cat <<MSG

Back up $STORE and its password now (password manager + an offline copy).

To let CI sign release APKs, from the repo root (the password is read
interactively by gh, not put on the command line):
  base64 -w0 "$STORE" | gh secret set KOTOBA_KEYSTORE_BASE64 --env release
  gh secret set KOTOBA_KEYSTORE_PASSWORD --env release
  gh secret set KOTOBA_KEY_ALIAS --env release --body $ALIAS
MSG
