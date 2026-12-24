"""Make the pictures of the README and the guide from a small library of made-up files.

    python packaging/screenshots.py --work FOLDER [--out docs/images]
    python packaging/screenshots.py --work FOLDER --serve-phone 600

Run it with the Python of the checkout with its ``dev`` and ``gui`` extras, and ffmpeg on PATH.
The window is opened without a screen and no sound device is opened. FOLDER gets the folders
Pictures, Videos and Music and a library of its own, and must not have them already: the script
never looks at files it did not make. Their paths can be read in the pictures, so choose a
FOLDER that tells nothing about you. On Linux, fonts are the system's; on Windows set
``QT_QPA_FONTDIR`` to the folder of the fonts.

The pictures in this repository were made on Linux with a FOLDER in a private mount, so that
they show a made-up home folder that really is there::

    unshare --map-root-user --mount sh -c 'mount --bind <venv> /srv && mount -t tmpfs none /home &&
        mkdir /home/sara && HOME=/home/sara /srv/bin/python packaging/screenshots.py \\
        --work /home/sara --library /home/sara/.local/share/mediasift'

``--serve-phone`` makes the same library, turns the phone page on at 127.0.0.1 only, prints the
address and the code, and waits: open them in a browser with a narrow window to photograph the
page of the phone.
"""

# ruff: noqa: E402  (the checkout goes on the path before anything is imported from it)
from __future__ import annotations

import argparse
import io
import math
import os
import random
import shutil
import sys
import time
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "src"), str(ROOT)]
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image, ImageDraw, ImageEnhance, ImageFilter
from PySide6.QtCore import QBuffer, QByteArray, QIODevice, Qt
from PySide6.QtGui import QColor, QGuiApplication, QPalette
from PySide6.QtWidgets import QApplication
from tests.media.audio import encode, retag, song, write_wav
from tests.media.ffmpeg_util import run_ffmpeg
from tests.media.images import build_exif, save_jpeg, save_png

from mediasift.api import Library
from mediasift.gui import sound
from mediasift.gui.app import application
from mediasift.gui.main_window import HISTORY, OVERVIEW, PHONE, MainWindow, use_language
from mediasift.gui.phone import network
from mediasift.gui.worker import LibraryWorker
from mediasift.web import PairingCode
from mediasift.web.server import PhoneServer

WINDOW = (1200, 760)
PICTURE = (1600, 1200)
EXAMPLE_URL = "http://192.168.1.20:8765/"
TAKEN = datetime(2026, 7, 18, 9, 0)
Point = tuple[float, float]


# --------------------------------------------------------------------------- drawings


def _sky(top: str, bottom: str, size: tuple[int, int]) -> Image.Image:
    ramp = Image.linear_gradient("L").resize(size)
    return Image.composite(Image.new("RGB", size, bottom), Image.new("RGB", size, top), ramp)


def _hills(
    draw: ImageDraw.ImageDraw, size: tuple[int, int], base: float, colour: str, seed: int
) -> None:
    width, height = size
    rng = random.Random(seed)
    heights = [base + rng.uniform(-0.09, 0.09) for _ in range(9)]
    points: list[Point] = [(width * i / 8, height * h) for i, h in enumerate(heights)]
    draw.polygon([*points, (width, height), (0, height)], fill=colour)


def _grain(picture: Image.Image, seed: int, strength: float = 0.08) -> Image.Image:
    """Fine noise, so that the drawings have the detail a photo has."""
    rng = random.Random(seed)
    small = (picture.width // 2, picture.height // 2)
    noise = Image.frombytes("L", small, rng.randbytes(small[0] * small[1])).resize(picture.size)
    return Image.blend(picture, Image.merge("RGB", (noise, noise, noise)), strength)


def beach(size: tuple[int, int] = PICTURE) -> Image.Image:
    w, h = size
    picture = _sky("#3a4f8f", "#ffb46b", size)
    draw = ImageDraw.Draw(picture)
    draw.ellipse((w * 0.58, h * 0.36, w * 0.76, h * 0.60), fill="#ffe08a")
    draw.rectangle((0, h * 0.55, w, h), fill="#2b6c8c")
    for row in range(10):
        y, half = h * (0.57 + row * 0.022), w * (0.09 - row * 0.006)
        draw.line((w * 0.67 - half, y, w * 0.67 + half, y), fill="#ffd27a", width=int(h * 0.007))
    draw.polygon([(0, h * 0.78), (w, h * 0.90), (w, h), (0, h)], fill="#d9b27c")
    draw.line((w * 0.16, h * 0.83, w * 0.20, h * 0.45), fill="#4a3424", width=int(w * 0.018))
    for dx, dy in ((-0.12, 0.03), (-0.08, -0.08), (0.02, -0.11), (0.11, -0.04), (0.10, 0.07)):
        tip = (w * (0.20 + dx), h * (0.45 + dy))
        draw.polygon([(w * 0.20, h * 0.43), tip, (w * 0.21, h * 0.48)], fill="#1f4d36")
    return picture


def mountain(size: tuple[int, int] = PICTURE) -> Image.Image:
    w, h = size
    picture = _sky("#4d8fd1", "#d8ecf7", size)
    draw = ImageDraw.Draw(picture)
    for peak, top, colour in ((0.28, 0.18, "#56647f"), (0.70, 0.27, "#6d7b95")):
        draw.polygon(
            [(w * (peak - 0.34), h * 0.66), (w * peak, h * top), (w * (peak + 0.34), h * 0.66)],
            fill=colour,
        )
        snow = [(peak - 0.09, top + 0.13), (peak, top), (peak + 0.09, top + 0.13)]
        snow += [(peak + 0.03, top + 0.10), (peak - 0.02, top + 0.15)]
        draw.polygon([(w * x, h * y) for x, y in snow], fill="#f4f7fb")
    draw.rectangle((0, h * 0.66, w, h), fill="#2f6f8f")
    _hills(draw, size, 0.90, "#3f7a46", 4)
    for tree in range(14):
        x, y = w * (0.03 + tree * 0.07), h * (0.86 + 0.04 * math.sin(tree * 2.3))
        draw.polygon([(x - w * 0.025, y), (x, y - h * 0.11), (x + w * 0.025, y)], fill="#234a30")
    return picture


def olive_grove(size: tuple[int, int] = PICTURE) -> Image.Image:
    w, h = size
    picture = _sky("#9fd0ee", "#f3ead0", size)
    draw = ImageDraw.Draw(picture)
    _hills(draw, size, 0.52, "#b7a75f", 7)
    draw.rectangle((0, h * 0.62, w, h), fill="#c99a5b")
    rng = random.Random(11)
    for row in range(3):
        for column in range(5 + row):
            x = w * (column + 0.5 + rng.uniform(-0.2, 0.2)) / (5 + row)
            y, r = h * (0.62 + row * 0.13), w * (0.035 + row * 0.014)
            draw.rectangle((x - r * 0.15, y - r * 0.3, x + r * 0.15, y + r), fill="#5d432c")
            for _ in range(9):
                dx, dy = rng.uniform(-r, r), rng.uniform(-r * 0.7, r * 0.3)
                leaf = (x + dx - r * 0.55, y + dy - r, x + dx + r * 0.55, y + dy - r * 0.1)
                draw.ellipse(leaf, fill=rng.choice(("#6f8552", "#849a68", "#5e7446")))
    return picture


def night_village(size: tuple[int, int] = PICTURE) -> Image.Image:
    w, h = size
    picture = _sky("#0c1233", "#3b3f70", size)
    draw = ImageDraw.Draw(picture)
    rng = random.Random(23)
    for _ in range(160):
        x, y = rng.uniform(0, w), rng.uniform(0, h * 0.5)
        draw.ellipse((x, y, x + 3, y + 3), fill="#f5f0d0")
    draw.ellipse((w * 0.12, h * 0.10, w * 0.22, h * 0.23), fill="#f2eec2")
    _hills(draw, size, 0.68, "#141a2e", 5)
    for house in range(8):
        x, y = w * (0.04 + house * 0.12), h * (0.70 + rng.uniform(-0.03, 0.08))
        draw.rectangle((x, y, x + w * 0.09, h), fill="#232946")
        draw.polygon([(x, y), (x + w * 0.045, y - h * 0.07), (x + w * 0.09, y)], fill="#51304a")
        for wx in (0.015, 0.055):
            left, top = x + w * wx, y + h * 0.05
            draw.rectangle((left, top, left + w * 0.02, top + h * 0.035), fill="#ffd169")
    return picture


def cat(size: tuple[int, int] = PICTURE, *, awake: bool = True, look: float = 0.0) -> Image.Image:
    w, h = size

    def box(x0: float, y0: float, x1: float, y1: float) -> tuple[float, float, float, float]:
        return (w * x0, h * y0, w * x1, h * y1)

    def shape(*points: Point) -> list[Point]:
        return [(w * x, h * y) for x, y in points]

    wall = "#e8d9c4" if awake else "#c9d5cf"
    picture = Image.new("RGB", size, wall)
    draw = ImageDraw.Draw(picture)
    draw.rectangle(box(0.66, 0.08, 0.92, 0.40), fill="#8ec1e0", outline="#7a5a40", width=18)
    draw.rounded_rectangle(box(0.04, 0.45, 0.96, 0.82), w * 0.06, fill="#a8483f")
    draw.rounded_rectangle(box(0.02, 0.70, 0.98, 0.98), w * 0.05, fill="#c25a4d")
    fur, dark = "#e59a3c", "#b86f22"
    draw.arc(box(0.56, 0.46, 0.84, 0.86), 300, 110, fill=fur, width=int(w * 0.045))
    draw.ellipse(box(0.34, 0.52, 0.70, 0.88), fill=fur)
    draw.ellipse(box(0.29, 0.26, 0.57, 0.62), fill=fur)
    draw.polygon(shape((0.30, 0.37), (0.31, 0.17), (0.40, 0.29)), fill=fur)
    draw.polygon(shape((0.56, 0.37), (0.55, 0.17), (0.46, 0.29)), fill=fur)
    for stripe in (0.40, 0.43, 0.46):
        draw.line(shape((stripe, 0.28), (stripe, 0.34)), fill=dark, width=14)
    for eye in (0.375, 0.485):
        if awake:
            draw.ellipse(box(eye - 0.035, 0.38, eye + 0.035, 0.46), fill="#f7f3c6")
            pupil = eye + look * 0.015
            draw.ellipse(box(pupil - 0.010, 0.385, pupil + 0.010, 0.455), fill="#1d1d1d")
        else:
            draw.arc(box(eye - 0.035, 0.37, eye + 0.035, 0.44), 20, 160, fill="#3b2410", width=12)
    draw.polygon(shape((0.415, 0.485), (0.445, 0.485), (0.43, 0.51)), fill="#d1647a")
    for side in (-1, 1):
        for tilt in (-0.02, 0.01, 0.04):
            start = (0.43 + side * 0.04, 0.52)
            draw.line(shape(start, (0.43 + side * 0.19, 0.51 + tilt)), fill="#fdf6e8", width=6)
    for paw in (0.39, 0.53):
        draw.ellipse(box(paw, 0.82, paw + 0.09, 0.90), fill="#f3c98d")
    return picture


# --------------------------------------------------------------------------- the made-up files


def make_pictures(folder: Path) -> None:
    holidays, home = folder / "Holidays 2026", folder / "Home"
    sent, downloads = folder / "WhatsApp Images", folder / "Downloads"
    scenes: list[tuple[Path, Callable[[], Image.Image], int]] = [
        (holidays / "beach-sunset.jpg", beach, 1),
        (holidays / "mountain-lake.jpg", mountain, 2),
        (holidays / "olive-grove.jpg", olive_grove, 3),
        (holidays / "village-at-night.jpg", night_village, 4),
        (home / "cat-on-the-sofa.jpg", cat, 5),
        (home / "cat-asleep.jpg", lambda: cat(awake=False), 6),
    ]
    made: dict[str, Image.Image] = {}
    for path, draw, number in scenes:
        picture = _grain(draw(), number)
        made[path.stem] = picture
        taken = TAKEN + timedelta(days=number, minutes=7 * number)
        exif = build_exif(taken=taken, make="Fairphone", model="FP5")
        save_jpeg(picture, path, quality=93, exif=exif)
    smaller = (1024, 768)
    save_jpeg(made["beach-sunset"].resize(smaller), sent / "IMG-20260719-WA0004.jpg", quality=58)
    brighter = ImageEnhance.Brightness(made["beach-sunset"]).enhance(1.12)
    save_jpeg(brighter, downloads / "beach-sunset edited.jpg", quality=90)
    save_jpeg(made["cat-on-the-sofa"].resize(smaller), sent / "IMG-20260723-WA0011.jpg", quality=60)
    save_png(made["mountain-lake"].resize((800, 600)), downloads / "mountain-lake small.png")
    for original, copy in (("beach-sunset", "beach-sunset (1).jpg"), ("olive-grove", "olive.jpg")):
        shutil.copy2(holidays / f"{original}.jpg", downloads / copy)


def _cat_film(work: Path, out: Path) -> Path:
    """Eight seconds of a cat that looks around, and then of the sea, with a melody."""
    frames = work / "frames"
    frames.mkdir(parents=True)
    wide = (960, 720)
    still = {
        "cat": [cat(wide, look=look) for look in (-1.0, 0.0, 1.0)],
        "asleep": [cat(wide, awake=False)],
        "sea": [beach(wide), mountain(wide)],
    }
    for number in range(80):
        second = number / 10
        if second < 3:
            picture = still["cat"][int(second) % 3]
        elif second < 5:
            picture = still["sea"][0]
        elif second < 6.5:
            picture = still["asleep"][0]
        else:
            picture = still["sea"][1]
        zoom = 1 + 0.02 * (number % 25) / 2
        size = (round(wide[0] * zoom), round(wide[1] * zoom))
        left, top = (size[0] - wide[0]) // 2, (size[1] - wide[1]) // 2
        frame = picture.resize(size).crop((left, top, left + wide[0], top + wide[1]))
        frame.resize((640, 480)).save(frames / f"{number:04}.png")
    tune = write_wav(work / "film.wav", song(31, 8.0))
    video = ["-framerate", "10", "-i", str(frames / "%04d.png"), "-i", str(tune)]
    quality = ["-c:v", "libx264", "-crf", "20", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest"]
    return run_ffmpeg([*video, *quality], out)


def make_videos(folder: Path, work: Path) -> None:
    original = _cat_film(work, folder / "cat-and-sea.mp4")
    small = ["-vf", "scale=320:-2", "-c:v", "libx264", "-crf", "31", "-c:a", "aac", "-b:a", "48k"]
    run_ffmpeg(["-i", str(original), *small], folder / "VID-20260721-WA0002.mp4")
    run_ffmpeg(["-i", str(original), "-c", "copy"], folder / "cat-and-sea (export).mkv")


def make_music(folder: Path, work: Path) -> None:
    songs = (("Morning Tide", 41), ("Olive Road", 57))
    album = folder / "The Paper Boats" / "Harbour"
    for number, (title, seed) in enumerate(songs, start=1):
        wav = write_wav(work / f"{seed}.wav", song(seed, 24.0))
        flac = encode(wav, work / f"{seed}.flac")
        tags = {"title": title, "artist": "The Paper Boats", "album": "Harbour"}
        tagged = retag(flac, album / f"{number:02} {title}.flac", {**tags, "track": str(number)})
        mp3 = encode(tagged, work / f"{seed}.mp3", "128k")
        retag(mp3, folder / "Downloads" / f"{title.lower()}.mp3", tags)
        encode(tagged, folder / "Phone" / f"{title}.opus", "64k")


def build_library(work: Path, library_dir: Path) -> None:
    """Make the files, scan them, search them and take the suggestions."""
    roots = [work / "Pictures", work / "Videos", work / "Music"]
    for folder in [*roots, library_dir]:
        if folder.exists() and any(folder.iterdir()):
            raise SystemExit(f"{folder} is not empty: give a folder of its own")
    scratch = work / "drawing"
    make_pictures(roots[0])
    make_videos(roots[1], scratch)
    make_music(roots[2], scratch)
    shutil.rmtree(scratch)
    with Library.open(library_dir) as library:
        for folder in roots:
            library.add_root(folder)
        library.scan()
        library.find_exact()
        library.find_similar()
        library.find_videos()
        library.find_audio()
        for kind in ("exact", "similar_image", "similar_video", "similar_audio"):
            library.suggest(kind)


def apply_something(library_dir: Path) -> None:
    """Move the exact copies and the similar pictures, so that the history has something."""
    with Library.open(library_dir) as library:
        for kind in ("exact", "similar_image"):
            library.apply(kind)


# --------------------------------------------------------------------------- the window


class ExampleServer(PhoneServer):
    """Listens on this computer only, and shows the address a home network would give."""

    @property
    def url(self) -> str:
        return EXAMPLE_URL if super().url else ""

    def _example(self, code: PairingCode) -> PairingCode:
        return replace(code, link=code.link.replace(super().url, EXAMPLE_URL))

    def new_code(self) -> PairingCode:
        return self._example(super().new_code())

    def code(self) -> PairingCode | None:
        found = super().code()
        return None if found is None else self._example(found)


def _on_this_computer(directory: Path, write: Any, **options: Any) -> ExampleServer:
    return ExampleServer(directory, write, **{**options, "host": "127.0.0.1", "port": 0})


def pause(app: QApplication, seconds: float) -> None:
    until = time.monotonic() + seconds
    while time.monotonic() < until:
        app.processEvents()
        time.sleep(0.01)


def settle(app: QApplication, window: MainWindow, seconds: float = 4.0) -> None:
    """Wait until the worker has nothing to do, then give the small pictures time to be read."""
    pause(app, 0.3)
    until = time.monotonic() + 60
    while window.worker.busy and time.monotonic() < until:
        pause(app, 0.1)
    pause(app, seconds)


def open_window(app: QApplication, library_dir: Path) -> MainWindow:
    worker = LibraryWorker.for_path(library_dir)
    window = MainWindow(worker)
    window.resize(*WINDOW)
    window.show()
    worker.start()
    until = time.monotonic() + 60
    while worker.directory is None and time.monotonic() < until:
        pause(app, 0.1)
    if worker.directory is None:
        raise SystemExit("the library did not open")
    settle(app, window)
    return window


def save(window: MainWindow, path: Path) -> None:
    """The window as a PNG with a palette: a third of the size, and looks the same here."""
    data = QByteArray()
    buffer = QBuffer(data)
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    window.grab().save(buffer, "PNG")
    picture = Image.open(io.BytesIO(bytes(data.data()))).convert("RGB")
    sharp = picture.filter(ImageFilter.SHARPEN) if picture.width > 1280 else picture
    sharp.thumbnail((1280, 1280))
    path.parent.mkdir(parents=True, exist_ok=True)
    few = sharp.quantize(160, method=Image.Quantize.MEDIANCUT, dither=Image.Dither.NONE)
    few.save(path, optimize=True)
    print(path.name, few.size, path.stat().st_size)


def dark(app: QApplication) -> None:
    """The colours of a dark system, which a window without a screen does not get by itself."""
    QGuiApplication.styleHints().setColorScheme(Qt.ColorScheme.Dark)
    app.setStyle("Fusion")
    colours = {
        "Window": "#2b2b2b",
        "WindowText": "#eeeeee",
        "Base": "#1f1f1f",
        "AlternateBase": "#2b2b2b",
        "Text": "#eeeeee",
        "Button": "#383838",
        "ButtonText": "#eeeeee",
        "Highlight": "#2a6fb8",
        "HighlightedText": "#ffffff",
        "ToolTipBase": "#383838",
        "ToolTipText": "#eeeeee",
        "PlaceholderText": "#9a9a9a",
        "Light": "#4a4a4a",
        "Midlight": "#404040",
        "Mid": "#303030",
        "Dark": "#1a1a1a",
    }
    palette = QPalette()
    for role, colour in colours.items():
        palette.setColor(getattr(QPalette.ColorRole, role), QColor(colour))
    for role in ("Text", "WindowText", "ButtonText"):
        group = QPalette.ColorGroup.Disabled
        palette.setColor(group, getattr(QPalette.ColorRole, role), QColor("#808080"))
    app.setPalette(palette)


def close(app: QApplication, window: MainWindow) -> None:
    window.close()
    window.worker.close()
    window.deleteLater()
    pause(app, 0.5)


def photograph(app: QApplication, library_dir: Path, out: Path) -> None:
    window = open_window(app, library_dir)
    for page, name in (
        (OVERVIEW, "overview"),
        ("similar_image", "similar-pictures"),
        ("similar_video", "similar-videos"),
        ("similar_audio", "similar-sounds"),
    ):
        window.show_page(page)
        settle(app, window)
        save(window, out / f"{name}.png")
    window.phone.factory = _on_this_computer
    window.phone.find_addresses = lambda: [network.Address("192.168.1.20", "Wi-Fi", network.WIFI)]
    window.show_page(PHONE)
    settle(app, window, 1)
    window.phone_page.turn_on()
    settle(app, window, 1)
    save(window, out / "phone-on-the-pc.png")
    window.phone.turn_off()
    window.set_language("ar")
    window.show_page("similar_image")
    settle(app, window)
    save(window, out / "similar-pictures-arabic.png")
    window.set_language("en")
    close(app, window)

    apply_something(library_dir)
    window = open_window(app, library_dir)
    window.show_page(HISTORY)
    settle(app, window, 2)
    save(window, out / "history.png")
    close(app, window)

    dark(app)
    window = open_window(app, library_dir)
    window.show_page("similar_audio")
    settle(app, window)
    save(window, out / "similar-sounds-dark.png")
    close(app, window)


def serve_phone(app: QApplication, library_dir: Path, seconds: float) -> None:
    window = open_window(app, library_dir)
    window.phone.turn_on("127.0.0.1")
    server = window.phone.server
    if server is None or (code := server.code()) is None:
        raise SystemExit("the phone page could not be turned on")
    print(f"open {server.url} and type the code {code.text}", flush=True)
    print(f"or open {code.link}", flush=True)
    pause(app, seconds)
    close(app, window)


def main() -> None:
    parser = argparse.ArgumentParser(description="Make the screenshots of the documentation.")
    parser.add_argument("--work", type=Path, required=True, help="an empty or new folder")
    parser.add_argument("--library", type=Path, help="default: FOLDER/library")
    parser.add_argument("--out", type=Path, default=ROOT / "docs" / "images")
    parser.add_argument("--serve-phone", type=float, metavar="SECONDS")
    chosen = parser.parse_args()
    work = chosen.work.absolute()
    library_dir = (chosen.library or work / "library").absolute()
    sound.default_output = sound.SilentOutput  # nothing is heard, and no device is opened
    app = application(["screenshots"])
    use_language("en")
    build_library(work, library_dir)
    if chosen.serve_phone:
        serve_phone(app, library_dir, chosen.serve_phone)
    else:
        photograph(app, library_dir, chosen.out.absolute())


if __name__ == "__main__":
    main()
