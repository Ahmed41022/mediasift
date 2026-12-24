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
    # Loaded by name: the command line must not depend on the window's libraries.
    start = importlib.import_module("mediasift.gui.start")
    try:
        code = start.open_window(env_of(ctx).library, language)
    except Exception as exc:
        if env_of(ctx).debug:
            raise
        say(f"error: {start.why_no_window(exc)}")
        code = ExitCode.FAILURE
    ctx.exit(int(code))
