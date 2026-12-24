#!/usr/bin/env bash
# Make the AppImage out of a package that packaging/build.py made.
#
#   packaging/linux/build.sh <bundle folder> <out folder>
#
# The result is <out>/MediaSift-<version>-x86_64.AppImage; <out>/AppDir is what is in it.
#
# Needs, in these variables:
#   APPIMAGETOOL  the program appimagetool   (packaging/linux/tools.sh downloads it, in CI)
#   RUNTIME       the AppImage runtime       (the same)
#   PYTHON        a Python that has PySide6 and Pillow, for the icon (default: python3)
set -euo pipefail

if [ $# -ne 2 ]; then
    echo "usage: $0 <bundle folder> <out folder>" >&2
    exit 2
fi
here=$(cd -- "$(dirname -- "$0")" && pwd)
root=$(cd -- "$here/../.." && pwd)
bundle=$(cd -- "$1" && pwd)
mkdir -p "$2"
out=$(cd -- "$2" && pwd)
python=${PYTHON:-python3}
: "${APPIMAGETOOL:?set it to the program appimagetool}"
: "${RUNTIME:?set it to the file of the AppImage runtime}"

fail() {
    echo "build.sh: $1" >&2
    exit 1
}

version=$(sed -n 's/^__version__ = "\(.*\)"$/\1/p' "$root/src/mediasift/__init__.py")
[ -n "$version" ] || fail "src/mediasift/__init__.py has no version"
for program in mediasift mediasift-window; do
    [ -f "$bundle/$program" ] || fail "$bundle is not a package: it has no program $program"
done
# The notices begin with the version of what was packed. A package of another version, or one
# without notices, must not become an AppImage.
notices=$bundle/THIRD-PARTY-NOTICES.txt
[ -f "$notices" ] || fail "the package has no licence notices"
case $(head -n 1 "$notices") in
    "MediaSift $version:"*) ;;
    *) fail "the package is not of version $version" ;;
esac

appdir=$out/AppDir
[ ! -e "$appdir" ] || fail "$appdir exists already: remove it, or choose another folder"
applications=$appdir/usr/share/applications
icons=$appdir/usr/share/icons/hicolor
metainfo=$appdir/usr/share/metainfo
mkdir -p "$appdir/usr/lib" "$appdir/usr/bin" "$applications" "$metainfo" \
    "$icons/scalable/apps" "$icons/256x256/apps"

cp -a -- "$bundle" "$appdir/usr/lib/mediasift"
"$python" "$root/packaging/notices.py" "$appdir/usr/lib/mediasift" --appimage
ln -s ../lib/mediasift/mediasift "$appdir/usr/bin/mediasift"
ln -s ../lib/mediasift/mediasift-window "$appdir/usr/bin/mediasift-window"

install -m 755 "$here/AppRun" "$appdir/AppRun"
install -m 644 "$here/mediasift.desktop" "$applications/mediasift.desktop"
install -m 644 "$here/io.github.ahmed41022.mediasift.appdata.xml" "$metainfo/"

# The icon in the package is the source; the picture of 256 pixels is made from it.
"$python" "$root/packaging/icons.py" "$out/icons" >/dev/null
install -m 644 "$bundle/_internal/mediasift/web/static/icon.svg" "$icons/scalable/apps/mediasift.svg"
install -m 644 "$out/icons/mediasift-256.png" "$icons/256x256/apps/mediasift.png"
# What appimagetool and desktops look for at the top.
ln -s usr/share/applications/mediasift.desktop "$appdir/mediasift.desktop"
cp -- "$icons/256x256/apps/mediasift.png" "$appdir/mediasift.png"
ln -s mediasift.png "$appdir/.DirIcon"

image=$out/MediaSift-$version-x86_64.AppImage
# The runtime is given, so that appimagetool downloads nothing. No update information: an
# AppImage with some can be told by other programs to ask a server for a newer one.
# The description is checked by the workflow, without the network.
# appimagetool is an AppImage itself; unpacked like this it needs no FUSE.
ARCH=x86_64 VERSION=$version "$APPIMAGETOOL" --appimage-extract-and-run \
    --no-appstream --runtime-file "$RUNTIME" "$appdir" "$image"
chmod +x "$image"
echo "$image"
