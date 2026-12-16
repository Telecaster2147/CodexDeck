"""Branded startup layer rendered while initial evidence becomes coherent."""

from __future__ import annotations

from collections.abc import Mapping

from rich.text import Text
from textual.widgets import Static

from codexdeck.config import VERSION
from codexdeck.presentation.tui.i18n import (
    startup_stages,
    startup_systems,
    t,
)
from codexdeck.presentation.tui.theme import state_colors

STARTUP_FRAME_INTERVAL = 0.08
STARTUP_DURATION = 0.7
STARTUP_MIN_DURATION = 0.25
STARTUP_FRAMES_PER_STAGE = 2
STARTUP_SYSTEMS = startup_systems("zh")
STARTUP_STAGES = startup_stages("zh")

STARTUP_LOGO = (
    " ██████╗ ██████╗ ██████╗ ███████╗██╗  ██╗",
    "██╔════╝██╔═══██╗██╔══██╗██╔════╝╚██╗██╔╝",
    "██║     ██║   ██║██║  ██║█████╗   ╚███╔╝ ",
    "██║     ██║   ██║██║  ██║██╔══╝   ██╔██╗ ",
    "╚██████╗╚██████╔╝██████╔╝███████╗██╔╝ ██╗",
    " ╚═════╝ ╚═════╝ ╚═════╝ ╚══════╝╚═╝  ╚═╝",
)

STARTUP_DECK_LOGO = (
    "██████╗ ███████╗ ██████╗██╗  ██╗",
    "██╔══██╗██╔════╝██╔════╝██║ ██╔╝",
    "██║  ██║█████╗  ██║     █████╔╝ ",
    "██║  ██║██╔══╝  ██║     ██╔═██╗ ",
    "██████╔╝███████╗╚██████╗██║  ██╗",
    "╚═════╝ ╚══════╝ ╚═════╝╚═╝  ╚═╝",
)


def startup_renderable(
    frame: int,
    *,
    compact: bool = False,
    language: str = "zh",
    colors: Mapping[str, str] | None = None,
    dark: bool = True,
    theme_name: str = "",
) -> Text:
    """Build one theme-aware, bilingual startup frame for wide or compact terminals."""

    palette = colors or state_colors(dark, theme_name)
    systems = startup_systems(language)
    stages = startup_stages(language)
    stage = min(frame // STARTUP_FRAMES_PER_STAGE, len(stages) - 1)
    text = Text(justify="center")
    if compact:
        text.append("CODEXDECK\n", style=f"bold {palette['info']}")
    else:
        for line in STARTUP_LOGO:
            text.append(f"{line}\n", style=f"bold {palette['info']}")
        for line in STARTUP_DECK_LOGO:
            text.append(f"{line}\n", style=f"bold {palette['text']}")
    text.append(f"\n{t('startup.subtitle', language)}\n\n", style=f"bold {palette['muted']}")

    for index, system in enumerate(systems):
        active = index <= stage
        text.append("◆ " if active else "◇ ", style=palette["info"] if active else palette["muted"])
        text.append(system, style=f"bold {palette['text']}" if active else palette["muted"])
        if index < len(systems) - 1:
            text.append("   " if compact else "    ")

    rail_width = 24 if compact else 40
    filled = max(1, round(rail_width * (stage + 1) / len(stages)))
    text.append("\n\n")
    text.append("━" * filled, style=palette["info"])
    text.append("─" * (rail_width - filled), style=palette["muted"])
    text.append(f"\n{stages[stage]}", style=f"bold {palette['text']}")
    text.append(
        f"\n\nv{VERSION} · {t('startup.skip', language)}",
        style=palette["muted"],
    )
    return text


class StartupOverlay(Static):
    """Short-lived brand layer shown while the initial snapshot is prepared."""
