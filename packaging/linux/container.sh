#!/usr/bin/env bash
# Try the AppImage on a clean system, inside its container. Run as root there, by CI only.
#
#   packaging/linux/container.sh <AppImage> <python>
#
# <python> runs smoke.py from the checkout this script is in: a Python that brings its own
# libraries, with NumPy, Pillow, pillow-heif and pytest, so that nothing of the system's Python
# can help the program. DISPLAY is a screen outside the container, so that no screen server
# brings libraries into it.
#
# First only what a desktop of the system has anyway is installed, and the window is opened
# with the real xcb platform plugin. ffmpeg comes after that, as it brings many libraries that
# could hide one the AppImage lacks. Then the whole smoke test.
set -euo pipefail

image=$1
python=$2
root=$(cd -- "$(dirname -- "$0")/../.." && pwd)
work=$(mktemp -d)
. /etc/os-release

# The libraries of any Linux desktop, which the AppImage does not bring: OpenGL and EGL
# (libglvnd with a driver), fontconfig and a font, D-Bus, GLib and Xlib with its XCB link.
expect=heic,raw,window,ffmpeg
case $ID in
    ubuntu | debian)
        export DEBIAN_FRONTEND=noninteractive
        install() { apt-get install -y -qq --no-install-recommends -o Dpkg::Use-Pty=0 "$@"; }
        apt-get update -qq
        desktop=(libgl1 libegl1 libfontconfig1 fonts-dejavu-core libdbus-1-3 libglib2.0-0
            libx11-6 libx11-xcb1)
        ffmpeg=ffmpeg
        ;;
    fedora)
        install() { dnf install -y -q --setopt=install_weak_deps=False "$@"; }
        desktop=(libglvnd-glx libglvnd-egl mesa-libGL mesa-libEGL fontconfig dejavu-sans-fonts
            dbus-libs glib2 libX11 libX11-xcb)
        ffmpeg=ffmpeg-free
        # Its ffmpeg cannot write H.264, which the test videos are made of. That the
        # program finds and starts it is checked below.
        expect=heic,raw,window
        ;;
    arch)
        install() { pacman -S --noconfirm --needed --noprogressbar "$@"; }
        pacman -Syu --noconfirm --noprogressbar
        desktop=(libglvnd mesa fontconfig ttf-dejavu dbus glib2 libx11)
        ffmpeg=ffmpeg
        ;;
    *)
        echo "container.sh: a system it does not know: $ID" >&2
        exit 1
        ;;
esac
install "${desktop[@]}"

# A container has no FUSE: the AppImage unpacks itself for each start. This variable is what
# --appimage-extract-and-run sets, and smoke.py leaves it in place.
export APPIMAGE_EXTRACT_AND_RUN=1
ln -s "$image" "$work/mediasift-window"
ln -s "$image" "$work/mediasift"

echo "--- the window on $PRETTY_NAME, before ffmpeg is there"
for platform in xcb offscreen; do
    if ! QT_QPA_PLATFORM=$platform MEDIASIFT_HOME=$work/library \
        "$work/mediasift-window" --check "$work/$platform.json"; then
        cat "$work/$platform.json" || true
        exit 1
    fi
    echo "ok      every page with $platform"
done

echo "--- with the ffmpeg of the system"
install "$ffmpeg"
MEDIASIFT_HOME=$work/library "$work/mediasift" --json doctor >"$work/doctor.json" || {
    cat "$work/doctor.json"
    exit 1
}
"$python" - "$work/doctor.json" <<'CHECK'
import json, sys
parts = json.load(open(sys.argv[1], encoding="utf-8"))["parts"]
for name in ("ffmpeg", "ffprobe"):
    print(name, parts[name])
    assert parts[name]["state"] == "ready"
    assert parts[name]["detail"].startswith("/usr/"), "not the system's"
CHECK
for platform in xcb offscreen; do
    echo "--- smoke test with $platform"
    QT_QPA_PLATFORM=$platform "$python" "$root/packaging/smoke.py" \
        --cli "$work/mediasift" --window "$work/mediasift-window" --expect "$expect"
done
