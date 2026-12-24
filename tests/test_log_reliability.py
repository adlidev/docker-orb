"""
Regression tests for lost, repeated or misordered log lines and for failures
that used to close the app. Where it matters, a stand-in `docker` program on
PATH is run for real, so argument handling and pipes are covered too.
"""
import asyncio
import json
import os
import stat
import sys
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest
from click.testing import CliRunner
from textual.selection import Selection
from textual.widgets import Button, Input

from docker_orb import compose as k
from docker_orb import config as cfg_mod
from docker_orb.cli import main
from docker_orb.logorder import ResumePoint, merge_by_time
from docker_orb.models import Container, LogLine, LogMode, SessionConfig
from docker_orb.viewer.app import ViewerApp
from docker_orb.viewer.panels.main_stream import MainStreamPanel
from docker_orb.viewer.panels.monitor import MonitorPanel
from docker_orb.viewer.panels.search import SearchPanel
from docker_orb.viewer.widgets import SaveDialog, StringEditModal

T0 = datetime(2026, 1, 1, tzinfo=timezone.utc)


def _line(content, seconds=None, source="a"):
    ts = None if seconds is None else T0 + timedelta(seconds=seconds)
    return LogLine(container_name=source, content=content, log_timestamp=ts)


def _container(name):
    return Container(name=name, project="proj", service="svc", phase="Running",
                     restart_count=0, ready=True)


@pytest.fixture
def fake_cli(tmp_path, monkeypatch):
    """Install a stand-in `docker` whose body is the given Python code."""
    def install(body):
        bindir = tmp_path / "bin"
        bindir.mkdir(exist_ok=True)
        exe = bindir / "docker"
        exe.write_text(f"#!{sys.executable}\nimport os, sys, time\nargs = sys.argv[1:]\n{body}\n")
        exe.chmod(exe.stat().st_mode | stat.S_IEXEC)
        monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}{os.environ['PATH']}")
    return install


@pytest.fixture(autouse=True)
def config_dir(tmp_path, monkeypatch):
    root = tmp_path / "config"
    monkeypatch.setattr(cfg_mod, "CONFIG_DIR", root)
    monkeypatch.setattr(cfg_mod, "STRINGS_FILE", root / "strings.yaml")
    monkeypatch.setattr(cfg_mod, "PROJECTS_DIR", root / "projects")
    root.mkdir()
    return root


def _app(**kwargs):
    kwargs.setdefault("mode", LogMode.STREAM)
    return ViewerApp(SessionConfig(project="proj", services=[], **kwargs))


@pytest.fixture(autouse=True)
def no_sources():
    with patch("docker_orb.compose.get_services", return_value=[]):
        yield


def _contents(app):
    return [l.content for l in app._buffer]


def _messages(app):
    # These sessions select nothing, which the app also mentions.
    return [n.message for n in app._notifications if "found for selected" not in n.message]


async def _until(condition, timeout=8.0):
    for _ in range(int(timeout / 0.05)):
        if condition():
            return
        await asyncio.sleep(0.05)
    raise AssertionError("condition not met in time")


# ─── Reading logs ─────────────────────────────────────────────────────────────

class TestReadingLogs:
    async def test_very_long_line_does_not_end_the_stream(self, fake_cli):
        fake_cli("print('2026-01-01T00:00:01Z ' + 'x' * 300_000)\n"
                 "print('2026-01-01T00:00:02Z after')")
        lines = [l async for l in k.stream_logs("a", "proj")]
        assert [len(l.content) for l in lines] == [300_000, 5]

    async def test_failure_reports_the_reason(self, fake_cli):
        fake_cli("sys.stderr.write('No such thing: a\\n'); sys.exit(1)")
        with pytest.raises(k.LogStreamError, match="No such thing: a"):
            [l async for l in k.stream_logs("a", "proj")]
        with pytest.raises(k.LogStreamError, match="No such thing: a"):
            await k.dump_logs("a", "proj")

    async def test_dump_interleaves_sources_by_time(self, fake_cli):
        fake_cli("for s in ((1, 3) if 'a' in args else (2, 4)):\n"
                 "    print(f'2026-01-01T00:00:0{s}Z event {s}')")
        app = _app(mode=LogMode.DUMP)
        async with app.run_test():
            await app._load_dump([_container("a"), _container("b")])
            assert _contents(app) == ["event 1", "event 2", "event 3", "event 4"]

    async def test_one_unreadable_source_does_not_stop_a_dump(self, fake_cli):
        fake_cli("if 'a' in args: sys.stderr.write('gone\\n'); sys.exit(1)\n"
                 "print('2026-01-01T00:00:01Z fine')")
        app = _app(mode=LogMode.DUMP)
        async with app.run_test():
            await app._load_dump([_container("a"), _container("b")])
            assert _contents(app) == ["fine"]
            assert any("gone" in m for m in _messages(app))

    async def test_dump_keeps_every_line(self, fake_cli):
        fake_cli("print('\\n'.join(f'2026-01-01T00:00:01Z line {i}' for i in range(20_500)))")
        app = _app(mode=LogMode.DUMP)
        async with app.run_test():
            await app._load_dump([_container("a")])
            assert len(app._buffer) == 20_500
            assert app._buffer[0].content == "line 0"


def test_merge_keeps_each_sources_own_order():
    a = [_line("a1", 1), _line("a-trace"), _line("a-late", 0), _line("a5", 5)]
    b = [_line("b2", 2)]
    assert [l.content for l in merge_by_time([a, b])] == ["a1", "a-trace", "a-late", "b2", "a5"]


# ─── Reconnecting ─────────────────────────────────────────────────────────────

class TestReconnecting:
    def test_resume_point_skips_only_what_was_shown(self):
        r = ResumePoint()
        assert [r.accept(_line(c, s)) for c, s in (("x", 1), ("y", 2), ("z", 2))] == [True] * 3
        r.reconnecting()
        replay = [("x", 1), ("y", 2), ("z", 2), ("new, same moment", 2), ("w", 3)]
        assert [r.accept(_line(c, s)) for c, s in replay] == [False, False, False, True, True]

    async def test_reconnect_does_not_repeat_lines(self, fake_cli, tmp_path):
        runs = tmp_path / "runs"
        fake_cli(f"open({str(runs)!r}, 'a').write('|'.join(args) + '\\n')\n"
                 f"n = len(open({str(runs)!r}).readlines())\n"
                 "for i in range(1, n + 1): print(f'2026-01-01T00:00:0{min(i, 9)}Z line {i}')")
        app = _app(since="1h", tail=50)
        app.RECONNECT_SECONDS = 0.05
        async with app.run_test():
            app.run_worker(app._stream_container("a"), name="stream-a")
            await _until(lambda: len(app._buffer) >= 3)
            assert _contents(app)[:3] == ["line 1", "line 2", "line 3"]
        first, second = runs.read_text().splitlines()[:2]
        assert "1h" in first and "--tail" in first
        assert "2026-01-01T00:00:01" in second and "--tail" not in second

    async def test_time_spent_disconnected_is_covered(self):
        """With nothing shown yet, each retry must look back to the start."""
        asked = []

        async def ends_at_once(*args, since=None, **kwargs):
            asked.append(since)
            return
            yield

        app = _app()
        app.RECONNECT_SECONDS = 0.6
        with patch.object(k, "stream_logs", ends_at_once):
            async with app.run_test():
                app.run_worker(app._stream_container("a"))
                await _until(lambda: len(asked) >= 5)
        assert asked[0] is None
        lookback = [int(s[:-1]) for s in asked[1:5]]
        assert lookback[0] >= 2 and lookback[-1] > lookback[0]

    async def test_a_stream_that_keeps_failing_says_so_once(self, fake_cli):
        fake_cli("sys.stderr.write('it is [/gone]\\n'); sys.exit(1)")
        app = _app()
        app.RECONNECT_SECONDS = 0.05
        async with app.run_test():
            app.run_worker(app._stream_container("a"))
            await _until(lambda: _messages(app))
            await asyncio.sleep(0.5)
            assert len(_messages(app)) == 1
            assert "it is [/gone]" in _messages(app)[0]

    async def test_last_line_of_a_burst_appears_without_waiting_for_the_next(self):
        async def burst(*args, **kwargs):
            for i in range(5):
                yield _line(f"line {i}", i)
            await asyncio.Event().wait()

        app = _app()
        with patch.object(k, "stream_logs", burst):
            async with app.run_test():
                app.run_worker(app._stream_container("a"))
                await _until(lambda: len(app._buffer) == 5, timeout=2)


# ─── What is shown, searched and saved ────────────────────────────────────────

class TestView:
    async def test_live_filter_hides_everywhere_and_can_be_undone(self, tmp_path):
        app = _app()
        async with app.run_test() as pilot:
            app.update_monitors(["boom"])
            for i in range(3):
                app._ingest(_line(f"boom {i}"))
            app._on_filters_edited((["boom"], False))
            app._ingest(_line("boom later"))
            await pilot.pause()
            out = tmp_path / "out.log"
            app._do_save(str(out))
            assert len(app.query_one("#stream-log").lines) == 0
            assert app.query_one(MonitorPanel)._lines == []
            assert "boom" not in out.read_text()

            app._on_filters_edited(([], False))
            await pilot.pause()
            assert len(app.query_one("#stream-log").lines) == 4
            assert len(app.query_one(MonitorPanel)._lines) == 4

    async def test_filter_set_before_launch_is_never_buffered(self):
        app = _app(filters=["noise"])
        async with app.run_test():
            app._ingest(_line("noise 1"))
            app.update_filters([])
            app._ingest(_line("noise 2"))
            assert _contents(app) == ["noise 2"]

    async def test_search_row_opens_the_line_it_shows(self):
        app = _app()
        async with app.run_test() as pilot:
            panel = app.query_one(SearchPanel)
            panel.search([_line(f"match {i}") for i in range(1200)], "match")
            await pilot.pause()
            rows = panel.query_one("#search-results").children
            assert len(rows) == len(panel._results) == 500
            assert panel._results[0].content in str(rows[0].children[0].render())
            assert "1200 results, showing newest 500" in str(
                panel.query_one("#search-header").render())

    async def test_long_stream_uses_bounded_memory(self):
        app = _app()
        async with app.run_test() as pilot:
            app._buffer_cap = 200
            panel = app.query_one(MainStreamPanel)
            panel.set_max_lines(200)
            for i in range(1000):
                app._ingest(_line(json.dumps({"level": "info", "msg": f"m{i}"})))
                if i % 100 == 0:
                    await pilot.pause()
            await pilot.pause()
            assert len(app.query_one("#stream-log").lines) <= 200
            assert len(panel._json_lines) <= 200
            assert "m999" in panel.get_parsed_json(999).message

    async def test_stream_is_capped_and_dump_is_not(self):
        for mode, cap in ((LogMode.STREAM, 20_000), (LogMode.DUMP, None)):
            app = _app(mode=mode)
            async with app.run_test():
                assert app.query_one("#stream-log").max_lines == app._buffer_cap == cap

    async def test_save_expands_home(self, tmp_path, monkeypatch):
        monkeypatch.setenv("HOME", str(tmp_path))
        app = _app()
        async with app.run_test():
            app._ingest(_line("hello"))
            app._do_save("~/out.log")
        assert "hello" in (tmp_path / "out.log").read_text()

    async def test_buttons_show_their_keys(self):
        app = _app()
        async with app.run_test() as pilot:
            app.push_screen(SaveDialog(default_name="x"))
            await pilot.pause()
            assert [str(b.label) for b in app.screen.query(Button)] == ["Save [Enter]", "Cancel [Esc]"]

    @pytest.mark.parametrize("panel_type", [SearchPanel, MonitorPanel, MainStreamPanel])
    async def test_collapse_and_expand_restores_height(self, panel_type):
        app = _app()
        async with app.run_test(size=(120, 50)) as pilot:
            panel = app.query_one(panel_type)
            panel.display = True
            await pilot.pause()
            before = panel.outer_size.height
            panel.toggle_collapsed()
            await pilot.pause()
            assert panel.outer_size.height < before
            panel.toggle_collapsed()
            await pilot.pause()
            assert panel.outer_size.height == before

    def test_received_at_can_be_compared_with_log_times(self):
        line = _line("x", 0)
        assert line.received_at > line.log_timestamp


class TestCopyingText:
    async def test_drag_selects_and_copies(self):
        app = _app()
        async with app.run_test(size=(100, 40)) as pilot:
            for text in ("first line", "second line"):
                app._ingest(_line(text))
            await pilot.pause()
            await pilot.mouse_down("#stream-log", offset=(4, 0))
            await pilot.hover("#stream-log", offset=(9, 1))
            await pilot.mouse_up("#stream-log", offset=(9, 1))
            await pilot.pause()
            assert app._paused
            await pilot.press("ctrl+c")
            assert app.clipboard.startswith("first line\n[a] secon")
            assert not app.clipboard.endswith(" ")

    async def test_selection_is_visible_and_text_stays_readable(self):
        app = _app()
        async with app.run_test(size=(100, 40)) as pilot:
            app._ingest(_line("hello"))
            await pilot.pause()
            log = app.query_one("#stream-log")
            app.screen.selections = {log: Selection(None, None)}
            await pilot.pause()
            highlight = app.screen.get_component_rich_style("screen--selection").bgcolor
            marked = [s for s in log.render_line(0) if s.style and s.style.bgcolor == highlight]
            assert "".join(s.text for s in marked) == "[a] hello"
            assert all(s.style.color != highlight for s in marked)
            # Nothing below the last line lights up.
            assert not [s for s in log.render_line(3) if s.style and s.style.bgcolor == highlight]


# ─── Failures that used to close the app ──────────────────────────────────────

class TestFailuresAreReported:
    async def test_listing_failure_at_launch(self, fake_cli):
        fake_cli("sys.stderr.write('cannot connect\\n'); sys.exit(1)")
        app = _app()
        with patch("docker_orb.compose.get_services", side_effect=lambda p: k._run(["x"])):
            async with app.run_test():
                await _until(lambda: _messages(app))
                assert "cannot connect" in _messages(app)[0]

    async def test_health_check_failure(self):
        app = _app()
        with patch("docker_orb.compose.get_container_statuses", side_effect=OSError("refused")):
            async with app.run_test():
                worker = app.run_worker(app._poll_health(["a"]))
                await _until(lambda: _messages(app))
                assert "refused" in _messages(app)[0]
                assert worker.is_running

    @pytest.mark.parametrize("key", ["f", "h", "m"])
    async def test_typo_in_saved_patterns(self, key, config_dir):
        (config_dir / "strings.yaml").write_text("filters: [a\nhighlights: : b")
        app = _app()
        async with app.run_test() as pilot:
            await pilot.press(key)
            await pilot.pause()
            assert isinstance(app.screen, StringEditModal)
            assert any("strings.yaml" in m and "line" in m for m in _messages(app))

    async def test_saving_never_overwrites_a_file_with_a_typo(self, config_dir):
        broken = "filters: [a\nhighlights: : b"
        (config_dir / "strings.yaml").write_text(broken)
        app = _app()
        async with app.run_test():
            app._on_filters_edited((["new"], True))
            assert app._config.filters == ["new"]
        assert (config_dir / "strings.yaml").read_text() == broken

    async def test_invalid_regex_keeps_the_dialog_open(self):
        app = _app()
        async with app.run_test() as pilot:
            await pilot.press("f")
            await pilot.pause()
            app.screen.query_one("#string-edit-input", Input).value = "/[/"
            await pilot.press("enter")
            await pilot.pause()
            assert isinstance(app.screen, StringEditModal)
            assert any("Invalid regex /[/" in m for m in _messages(app))

    @pytest.mark.parametrize("text", ["filters: [a\nx: : b", "- just\n- a list", "mode: sideways"])
    def test_bad_session_file_is_a_config_error(self, text, config_dir):
        path = config_dir / "projects" / "proj" / "mine.yaml"
        path.parent.mkdir(parents=True)
        path.write_text(text)
        with pytest.raises(cfg_mod.ConfigFileError, match="mine.yaml"):
            cfg_mod.load_session_config("proj", "mine")

    def test_command_line_errors_are_one_line(self, fake_cli, monkeypatch):
        bad_regex = CliRunner().invoke(main, ["-n", "proj", "-p", "x", "-f", "/[/"])
        assert bad_regex.exit_code == 1 and "Invalid regex /[/" in bad_regex.output

        monkeypatch.setenv("PATH", "/nonexistent")
        missing = CliRunner().invoke(main, [])
        assert missing.exit_code == 1 and "not found on your PATH" in missing.output
