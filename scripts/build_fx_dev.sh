#!/usr/bin/env bash
# Build the development fx pin: one recorded fx commit, built with its own Zig release
# inside this checkout. The shipped engine stays FX_RELEASE_VERSION (gact/acp/fx_packaging.py);
# a development stack runs this build through CLIO_FX_BIN.
#
#   FX_SRC=/path/to/fx bash scripts/build_fx_dev.sh  # prints the binary path and its sha256
#   CLIO_FX_BIN="$(bash scripts/build_fx_dev.sh --path)" uv run clio-agent serve
#
# FX_SRC names a local fx clone holding the commit for the first build. It is only read:
# the build runs in a shared clone under .cloud-run/fx-dev.
set -euo pipefail

FX_DEV_COMMIT=903704f61dd67351afb4824f3c6e6e0645453c56
ZIG_VERSION=0.17.1
ZIG_SHA256_X86_64_LINUX=3581863e3cbcfd0fce0efc682ce7e9e93da96668a977791d356a26d2a7e9b17a
# Two clean builds of the commit gave this binary; a different sha means a different build.
FX_DEV_SHA256_X86_64_LINUX=bf0cc35863bb4a5f02d80fcad74434a642804f9933bcf624fd245b2442b1d3cd

root="$(cd "$(dirname "$0")/.." && pwd)"
work="$root/.cloud-run/fx-dev"
zig_dir="$work/zig-$ZIG_VERSION"
src="$work/src-${FX_DEV_COMMIT:0:12}"
bin="$src/zig-out/bin/fx"

log() { [[ "${1:-}" == "--path" ]] || echo "$2" >&2; }
mode="${1:-}"

if [[ ! -x "$bin" ]]; then
  [[ "$(uname -sm)" == "Linux x86_64" ]] || { echo "build_fx_dev: only Linux x86_64 is pinned" >&2; exit 2; }
  if [[ ! -d "$src/.git" ]]; then
    : "${FX_SRC:?set FX_SRC to a local fx clone holding $FX_DEV_COMMIT}"
    git -C "$FX_SRC" cat-file -e "$FX_DEV_COMMIT^{commit}"
    log "$mode" "cloning fx $FX_DEV_COMMIT from $FX_SRC"
    git clone --quiet --shared --no-checkout "$FX_SRC" "$src"
    git -C "$src" -c advice.detachedHead=false checkout --quiet "$FX_DEV_COMMIT"
  fi
  if [[ ! -x "$zig_dir/zig" ]]; then
    log "$mode" "fetching zig $ZIG_VERSION"
    tarball="$work/zig-$ZIG_VERSION.tar.xz"
    curl -fsSL -o "$tarball" "https://ziglang.org/download/$ZIG_VERSION/zig-x86_64-linux-$ZIG_VERSION.tar.xz"
    echo "$ZIG_SHA256_X86_64_LINUX  $tarball" | sha256sum -c --quiet -
    mkdir -p "$zig_dir"
    tar -xJf "$tarball" -C "$zig_dir" --strip-components=1
    rm -f "$tarball"
  fi
  log "$mode" "building fx (ReleaseSafe)"
  (
    cd "$src"
    ZIG_GLOBAL_CACHE_DIR="$work/zig-cache" ZIG_LOCAL_CACHE_DIR="$src/.zig-cache" \
      "$zig_dir/zig" build -Doptimize=ReleaseSafe -Dupdate-channel=dev >&2
  )
fi

sha="$(sha256sum "$bin" | cut -d' ' -f1)"
if [[ "$sha" != "$FX_DEV_SHA256_X86_64_LINUX" ]]; then
  echo "build_fx_dev: $bin has sha256 $sha, not the pinned $FX_DEV_SHA256_X86_64_LINUX" >&2
  exit 3
fi
if [[ "$mode" == "--path" ]]; then
  echo "$bin"
else
  echo "fx commit  $FX_DEV_COMMIT"
  echo "fx binary  $bin"
  echo "version    $("$bin" --version 2>&1 | head -1)"
  echo "sha256     $sha (matches the pin)"
fi
