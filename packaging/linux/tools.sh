#!/usr/bin/env bash
# Download appimagetool and the AppImage runtime, each at a fixed version, and check them.
#
#   packaging/linux/tools.sh <folder>
#
# For CI only: no program is downloaded to anybody's own computer.
#
# The runtime is the start of every AppImage. packaging/licenses/components.toml says what is in
# this version of it: change both together.
set -euo pipefail

appimagetool_url=https://github.com/AppImage/appimagetool/releases/download/1.9.1/appimagetool-x86_64.AppImage
appimagetool_sha256=ed4ce84f0d9caff66f50bcca6ff6f35aae54ce8135408b3fa33abfc3cb384eb0
runtime_url=https://github.com/AppImage/type2-runtime/releases/download/20251108/runtime-x86_64
runtime_sha256=2fca8b443c92510f1483a883f60061ad09b46b978b2631c807cd873a47ec260d

if [ $# -ne 1 ]; then
    echo "usage: $0 <folder>" >&2
    exit 2
fi
if [ "${CI:-}" != true ]; then
    echo "tools.sh: these programs are downloaded in CI only" >&2
    exit 1
fi

# fetch <url> <sha256> <file>
fetch() {
    curl --fail --silent --show-error --location --retry 3 --proto '=https' --output "$3" "$1"
    echo "$2  $3" | sha256sum --check --quiet
}

mkdir -p "$1"
fetch "$appimagetool_url" "$appimagetool_sha256" "$1/appimagetool"
fetch "$runtime_url" "$runtime_sha256" "$1/runtime"
chmod +x "$1/appimagetool"
