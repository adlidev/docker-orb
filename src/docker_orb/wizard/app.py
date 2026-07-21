"""
docker-orb setup wizard — single-page form.
Returns a SessionConfig on completion or None if the user cancels.
"""
from __future__ import annotations

from textual.app import App
from textual.binding import Binding

from .. import _scrollbar
from ..models import SessionConfig
from .screens import SinglePageWizard

_scrollbar.install()


class WizardApp(App[SessionConfig | None]):

    TITLE = "docker-orb setup"
    CSS_PATH = "wizard.tcss"

    BINDINGS = [
        Binding("ctrl+q", "quit", "Cancel", show=True),
    ]

    def __init__(self, initial_project: str = "default") -> None:
        super().__init__()
        self._initial_project = initial_project

    def on_mount(self) -> None:
        self.push_screen(
            SinglePageWizard(initial_project=self._initial_project),
            self._on_done,
        )

    def _on_done(self, config: SessionConfig | None) -> None:
        self.exit(config)

    def action_quit(self) -> None:
        self.exit(None)
