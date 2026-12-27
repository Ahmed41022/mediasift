# Licences of what we ship

For the owner of the project and whoever makes a release. This was written by reading the licences and
the official pages, not by a lawyer.

MediaSift's own code is under the MIT licence. The wheel and the sdist contain only that code. The
Windows installer and the AppImage also contain other people's software, and passing that on has
conditions.

## What is in a package

`packaging/licenses/components.toml` is the full list. In short:

| Part | Licence we use | Condition for us |
|---|---|---|
| Python, NumPy, Pillow, rawpy, pi-heif, click, Rich and other Python packages, with most libraries inside them | MIT, BSD, PSF, Apache 2.0, zlib and similar | keep the copyright lines and texts with the package |
| Qt, PySide6, Shiboken | LGPL 3 | see below |
| libheif, libde265 | LGPL 3 or later | see below |
| LibRaw | CDDL 1.0 (or LGPL 2.1) | its text, and where its source is |
| On Linux: GLib, libsystemd, Libgcrypt and others from Ubuntu | mostly LGPL 2.1 or later, MIT | see below |
| PyInstaller's start program | GPL 2 with an exception for programs made with it | none; its text is included |
| GCC runtime libraries | GPL 3 with the runtime exception | none for programs; text included |
| Microsoft Visual C++ runtime | Microsoft's terms, not free software | unchanged files, together with a program |
| Public Suffix List inside Qt | MPL 2.0 | say where its source is |

Not in a package: ffmpeg, x264, x265, GNU Readline, GNU dbm, Berkeley DB, the modules of Qt that are
offered under the GPL only (Virtual Keyboard, Wayland Compositor and others), pillow-heif (its wheels
carry x265). `packaging/notices.py` stops the build when one of them turns up.

## Why this is allowed

**The LGPL** lets a program under any licence use a library if people who get it can replace the
library with a changed one. What sections 4 of the LGPL 3 and 6 of the LGPL 2.1 ask, and how it is met:

| Asked | Met by |
|---|---|
| say clearly that the library is used, and under this licence | `THIRD-PARTY-NOTICES.txt` in the package, and the About box |
| include the texts of the LGPL, and of the GPL for version 3 | folder `licenses` in the package |
| where the program shows copyright notices, show those of the libraries too | the About box opens the notices |
| the library can be replaced | it is a file of its own in `_internal`, nothing checks it, the notice says how; MediaSift's own source and build scripts are public |
| allow taking the program apart to find errors in such changes | the MIT licence allows everything |
| the source of exactly this version | the address for each library is in the notice |

The strict wording of the LGPL speaks of a library that is "already present on the user's computer".
We ship the libraries ourselves. That is covered too: everything needed to build the package again with
another library is public (LGPL 3, 4 d 0; LGPL 2.1, 6 a and d), and the source must be offered.

**Source on other servers.** The GPL 3, which the LGPL 3 refers to, says in section 6 d that the source
may be on somebody else's server, as long as we say where and it stays there. So the libraries "2.1 or
later" are passed on under version 3.

**The LGPL 2.1 has no such sentence** and asks for the source "from the same place" as the program. Two
parts are concerned. LibRaw may also be used under the CDDL, which only asks that we say where the source
is, so that is what we chose. libfuse is inside the start program of an AppImage, with a small change:
each release has its source, and that of the start program, in `appimage-runtime-source.tar.gz`. A new
version of the start program means changing `packaging/linux`, `release.yml` and
`texts/appimage-runtime.txt` together.

**PyInstaller** gives "unlimited permission" to distribute programs made with it. **The GCC exception**
allows the runtime libraries in programs under any licence.

## What to keep in mind when something changes

- **A new or newer dependency.** `notices.py` stops the build and names what it does not know: a program
  file, a Python package, a licence, or a version of a wheel that nobody has looked at. Then:
  1. Look into the wheel: `*.dist-info/licenses`, `*.dist-info/sboms`, the folder `*.libs`, and the
     strings in the files. A new version can bring other libraries.
  2. Add the component, or its new version to `reviewed`, with what you found. Don't guess a licence; ask
     its authors when it is not written down.
  3. If the licence is not in `allowed`, decide whether we may ship it before adding it there.
  4. Keep a text in `packaging/licenses/texts` only when no installed package has it.
- **Never one file.** PyInstaller can pack everything into a single program. Then nobody could replace a
  library, and the LGPL would not be met. The same goes for linking Qt statically, and for a check that
  refuses changed files.
- **A new version of Qt or PySide6** needs `reviewed` and the list in `texts/qt-parts.txt` compared with
  https://doc.qt.io/qt-6/licenses-used-in-qt.html.
- **The addresses must work** for as long as a version can be downloaded. Look at them at each release;
  if one is gone, attach that source to the release.
- **Another build system than Ubuntu 22.04** brings other libraries, and the build says which.

## Open

1. **Patents on HEVC.** A photo in HEIC format is a picture in HEVC, and libde265 decodes it. Its licence is
   about copyright and says nothing about patents of others. Access Advance, which licenses such patents,
   writes: "In general, HEVC software downloaded by users requires a license", with exceptions it does
   not list (https://accessadvance.com/faq/). Whether this holds for a free program, and in which countries,
   is a question for a lawyer. The careful way out is to leave `pi_heif` out of the packages; MediaSift
   then says that HEIC cannot be read, and people can add `pi-heif` when they install it with pip.
   The owner decided on 2026-12-27 to keep HEIC in the packages of 0.1.0.
2. **Microsoft's runtime.** Microsoft allows passing on these files to people with a licence of Visual Studio.
   Ours come from Python, Qt, NumPy and rawpy, who pass them on in their own packages. That is what
   everybody does, but Microsoft's text does not mention it. `vcomp140.dll` is of the same kind.
3. **A few versions are unknown.** The wheels do not say which version of dav1d, libyuv, libffi or winpthreads
   they carry, nor whether JasPer is inside LibRaw on Windows. The notice names them without a version.
4. **Qt SVG** has the text of one more licence (HPND) in its source, and its documentation has an empty list
   of parts of others. It was not found out which file it is for. The licence only asks to keep a
   copyright line.
