# Contributing

## Set up and test

Python 3.11 or newer, and ffmpeg on PATH for the video and sound tests.

```
python -m venv .venv
.venv\Scripts\activate              # Linux: source .venv/bin/activate
pip install -e ".[dev,heic,raw,gui]"
ruff check .
ruff format --check .
mypy
mypy --platform linux               # and --platform win32 on Linux
pytest -m "not bench and not realbin"
```

`bench` tests are performance benchmarks, and `realbin` tests use the real Recycle Bin or Trash.
CI runs the rest on Windows and Linux.

## Rules

- One branch and one pull request per task in [docs/PLAN.md](docs/PLAN.md).
- Nothing is ever deleted directly. Every move is logged first and can be undone.
- The core never imports a GUI library; interfaces use `mediasift.api` only.
- Test media is generated inside the tests. Never add real photos, videos or audio.
- Code that moves files needs tests for dry run, undo, files changed since the scan, and read-only
  targets.
- Log non-trivial decisions at the end of [DECISIONS.md](DECISIONS.md); never edit past entries.

## Make a package

The package is a folder with two programs that need nothing else installed. Use a virtual environment
that has only what is pinned:

```
python -m venv build-env
build-env\Scripts\python -m pip install --require-hashes --only-binary :all: -r packaging/requirements.txt
build-env\Scripts\python packaging/build.py --out dist
python packaging/smoke.py --cli dist\MediaSift\mediasift.exe --window dist\MediaSift\mediasift-window.exe --expect heic,raw,window,ffmpeg
```

On Linux the folder of the environment is `bin` and the programs have no `.exe`. `smoke.py` runs with
the Python of your checkout (`dev` extra), and tries the package as a user would. ffmpeg is never put
into the package. The workflows in `.github/workflows` do the same in CI, and make the installer, the
AppImage and the Python packages there: see the first lines of `packaging/windows/build.ps1`,
`packaging/linux/build.sh` and `packaging/wheel.py`. Try installers in CI or in a virtual machine, not
on the computer you work on.

The build stops when something is in the package that nobody has looked at yet: a library, a
licence, a new version of a wheel. [docs/licences.md](docs/licences.md) says what to do then.

## Make a release

1. Set the new version in `src/mediasift/__init__.py`, the one place that has it, and give it a dated
   section in `CHANGELOG.md`: `## 1.2.3 - 2027-01-31`.
2. Merge to `main`, then push a tag `v<version>`.
3. The Release workflow builds and tests everything, checks the files, and makes a **draft** release
   with `SHA256SUMS`. A person looks at it and publishes it.

The same workflow started by hand does everything but the release.

## Screenshots

`python packaging/screenshots.py --work FOLDER` makes a small library of made-up files and the
pictures in `docs/images`. Its first lines say how, and how to photograph the page of the phone.
