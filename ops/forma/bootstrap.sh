#!/usr/bin/env bash
# forma (https://github.com/wrong-nebula/forma, GPL-3.0-or-later), built once
# from its source: the commit named in ops/forma/forma.lock (version, commit,
# SHA256 and size of GitHub's source archive of that commit, Rust toolchain),
# built with Cargo against its own Cargo.lock (--locked: every crate is checked
# against the checksum recorded there). Run as the user that owns the path
# ops/forma/install.sh reads (chris on MAG):
#   ~/.cache/mag-stack/forma/forma-<version>-<commit12>/bin/{forma,forma-mcp}
# Needs Cargo of that user (rustup, ~/.cargo/bin); with rustup the pinned
# toolchain is installed for that user if it is missing. Nothing is linked
# into a MAG binary: forma stays a program of its own (ops/forma/bridge.py
# runs forma-mcp as a separate process). The source archive and the licence
# are kept beside the build.
# Idempotent: a verified build is left alone. The build has one writer (a
# lock) and is only put in place complete and smoke-tested.
#   bash ops/forma/bootstrap.sh [--verify-only]
set -euo pipefail
SOURCE="$(cd -- "$(dirname -- "$(readlink -f "$0")")/../.." && pwd)"
read -r VERSION COMMIT SHA256 SIZE RUST < "$SOURCE/ops/forma/forma.lock"
[[ $VERSION =~ ^[0-9]+\.[0-9]+\.[0-9]+$ && $COMMIT =~ ^[0-9a-f]{40}$ && $SHA256 =~ ^[0-9a-f]{64}$ && $SIZE =~ ^[0-9]+$ && $RUST =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] \
  || { echo 'ops/forma/forma.lock is malformed' >&2; exit 1; }
NAME="forma-$VERSION-${COMMIT:0:12}"
URL="https://codeload.github.com/wrong-nebula/forma/tar.gz/$COMMIT"
CACHE="${MAG_FORMA_CACHE:-$HOME/.cache/mag-stack}/forma"
ARCHIVE="$CACHE/forma-$COMMIT.tar.gz"
MARK="$SHA256 rust-$RUST"

archive_ok() {
  [[ -f $ARCHIVE && ! -L $ARCHIVE && $(stat -c %s "$ARCHIVE") == "$SIZE" ]] || return 1
  printf '%s  %s\n' "$SHA256" "$ARCHIVE" | sha256sum -c --quiet - >/dev/null 2>&1
}
# Built from the verified archive with the pinned toolchain: the mark says so.
built_ok() { [[ -x $CACHE/$NAME/bin/forma && -x $CACHE/$NAME/bin/forma-mcp && "$(cat "$CACHE/$NAME/.mag-verified" 2>/dev/null)" == "$MARK" ]]; }

if [[ ${1:-} == --verify-only ]]; then
  built_ok || { echo "forma $VERSION is not built from the verified source in $CACHE" >&2; exit 1; }
  echo "forma OK: $("$CACHE/$NAME/bin/forma" --version 2>/dev/null | head -1) in $CACHE/$NAME"
  exit 0
fi
mkdir -p "$CACHE"
if built_ok; then
  echo "forma $VERSION already built and verified"
  exit 0
fi

# Cargo of this user; the toolchain of the lock when rustup is there.
export PATH="$HOME/.cargo/bin:$PATH"
if command -v rustup >/dev/null; then
  rustup toolchain list | grep -q "^$RUST-" || rustup toolchain install "$RUST" --profile minimal --no-self-update
  cargo=(rustup run "$RUST" cargo)
elif command -v cargo >/dev/null; then
  have=$(cargo --version | awk '{print $2}')
  [[ $have == "$RUST" ]] || echo "forma: Cargo $have instead of the pinned $RUST (install rustup to pin it)" >&2
  cargo=(cargo)
else
  echo 'forma: no Cargo for this user; install rustup (https://rustup.rs, no sudo, ~/.cargo) and run again' >&2
  exit 1
fi

exec 9>"$CACHE/.build.lock"
flock -n 9 || { echo 'another build of forma is running' >&2; exit 1; }
if ! archive_ok; then
  curl --fail --location --retry 3 --silent --show-error --proto '=https' --proto-redir '=https' -o "$ARCHIVE.part" "$URL"
  [[ $(stat -c %s "$ARCHIVE.part") == "$SIZE" ]] || { echo 'forma: source archive has the wrong size' >&2; exit 1; }
  printf '%s  %s\n' "$SHA256" "$ARCHIVE.part" | sha256sum -c --quiet -
  mv -f "$ARCHIVE.part" "$ARCHIVE"
fi
# Unpack and build beside the old build and swap, so a half-built forma is never used.
work="$CACHE/.$NAME.build"
rm -rf -- "$work"
mkdir -p "$work/out/bin"
tar -xzf "$ARCHIVE" -C "$work" --no-same-owner
# GitHub names the archive's directory after the repository. Upstream renamed
# it (forma -> sculta, 2026-12), which changed the archive's bytes but not the
# commit: the directory is found by the commit, whatever the name before it.
src=$(find "$work" -mindepth 1 -maxdepth 1 -type d -name "*-$COMMIT")
[[ -n $src && $src != *$'\n'* ]] || { echo 'forma: source archive has no directory of the pinned commit' >&2; exit 1; }
[[ -f $src/Cargo.lock ]] || { echo 'forma: source archive has no Cargo.lock' >&2; exit 1; }
# Builds run on the CPUs that are not the models' (AGENTS.md).
pin=()
cpus=$(sed -n 's/^MAG_BUILD_CPUS=//p' /etc/mag-stack/hardware.env 2>/dev/null || :)
command -v taskset >/dev/null && [[ $(nproc --all) -gt 55 ]] && pin=(taskset -c "${cpus:-28-55}")
export CARGO_TARGET_DIR="$work/target"
(cd "$src" && "${cargo[@]}" fetch --locked)
(cd "$src" && nice -n 10 "${pin[@]}" "${cargo[@]}" build --release --locked --offline -p forma-cli -p forma-mcp)
install -m 0755 "$CARGO_TARGET_DIR/release/forma" "$CARGO_TARGET_DIR/release/forma-mcp" "$work/out/bin/"
install -m 0644 "$src/LICENSE" "$work/out/LICENSE"
printf 'forma %s, commit %s\nsource: %s (sha256 %s)\nbuilt with Rust %s\n' "$VERSION" "$COMMIT" "$URL" "$SHA256" "$RUST" > "$work/out/SOURCE"
# Smoke test: the CLI knows its version, the MCP server lists its tools.
"$work/out/bin/forma" --version | grep -qF "$VERSION" || { echo 'forma: built CLI does not report its version' >&2; exit 1; }
printf '%s\n' '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{}}' '{"jsonrpc":"2.0","id":2,"method":"tools/list","params":{}}' \
  | timeout 20 "$work/out/bin/forma-mcp" | grep -q '"name":"eval"' || { echo 'forma: built MCP server does not list its tools' >&2; exit 1; }
printf '%s\n' "$MARK" > "$work/out/.mag-verified"
rm -rf -- "${CACHE:?}/$NAME"
mv "$work/out" "$CACHE/$NAME"
rm -rf -- "$work"
echo "forma $VERSION built from $COMMIT and verified in $CACHE/$NAME"
