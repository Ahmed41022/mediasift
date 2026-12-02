"""``mediasift gui``: open the window."""

from __future__ import annotations

import importlib

import click

from mediasift.api import ExitCode
from mediasift.cli.common import Leaf, env_of, say

# The window's languages. Listed here because the command line may not import the window;
# a window test checks that the two lists agree.
LANGUAGES = ("ar", "en")


@click.command(cls=Leaf)
@click.option(
    "--language",
    type=click.Choice(LANGUAGES),
    default=None,
    help="Language of the window. Default: the system's when the window has it, else English.",
)
@click.pass_context
def gui(ctx: click.Context, language: str | None) -> None:
    """Open the window to review groups with pictures side by side."""
    try:
        # Loaded by name: the command line must not depend on the window's libraries.
        app = importlib.import_module("mediasift.gui.app")
    except ImportError as exc:
        say(f"error: the window needs PySide6 ({exc})")
        say("install it with: pip install 'mediasift[gui]'")
        ctx.exit(int(ExitCode.FAILURE))
    ctx.exit(int(app.run(env_of(ctx).library, language=language)))
