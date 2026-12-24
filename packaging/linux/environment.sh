#!/usr/bin/env bash
# Check that ffmpeg started by the AppImage gets the environment the AppImage was started with,
# with nothing added by the AppImage, its runtime or the package.
#
#   packaging/linux/environment.sh <AppImage>
set -euo pipefail

image=$1
work=$(mktemp -d)
mkdir "$work/library"
printf '#!/bin/sh\nenv > "%s/told"\necho ffmpeg version spy\n' "$work" >"$work/ffmpeg"
chmod +x "$work/ffmpeg"
printf '[tools]\nffmpeg = "%s/ffmpeg"\n' "$work" >"$work/library/config.toml"

# doctor may say that the spy is no real ffmpeg; all that matters is what it was told.
env -i HOME="$work" PATH=/usr/bin:/bin LANG=C.UTF-8 "$image" --library "$work/library" doctor \
    >"$work/doctor" 2>&1 || true
[ -f "$work/told" ] || { cat "$work/doctor"; echo "environment.sh: ffmpeg was not started" >&2; exit 1; }

# These are of the spy's own shell.
added='^(PWD|SHLVL|OLDPWD|_)='
if ! diff <(printf 'HOME=%s\nLANG=C.UTF-8\nPATH=/usr/bin:/bin\n' "$work") \
    <(grep -vE "$added" "$work/told" | sort); then
    echo "environment.sh: ffmpeg does not get the environment the AppImage was started with" >&2
    exit 1
fi
echo "ok      ffmpeg gets the environment the AppImage was started with"
