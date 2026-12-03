# Copyright 2025 IBM Corp.
# Licensed under the Apache License, Version 2.0
"""Run the UI's Playwright suite (src/skillberry_store/ui/e2e) against the store.

The specs drive the real GUI in a browser and seed their own data through the
API, so they need a running store that serves the built UI. ``run_sbs`` is that
store, on http://localhost:8000; this test points Playwright at it through
``PLAYWRIGHT_BASE_URL`` (which also stops Playwright from starting a Vite dev
server of its own).

Hosting the run here, rather than in a separate make target, is what puts the
GUI suite under ``make test`` / ``make test-e2e`` and therefore under CI, which
is how the Playwright specs had rotted unnoticed.

Prerequisites: the UI bundle (``make ui-build``), the UI's node_modules and a
Playwright chromium (``make ui-e2e-browsers``). A checkout without a node
toolchain must still be able to run the Python suite, so a missing prerequisite
skips locally -- but fails under CI (``CI`` set, as GitHub Actions does), where
a skip would silently drop the GUI tests again.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from skillberry_store.fast_api.server import ui_dist_dir

UI_DIR = Path(__file__).resolve().parents[2] / "ui"
BASE_URL = "http://localhost:8000"

# Launching, not just locating, the browser: a downloaded chromium still fails
# when the host lacks its shared libraries.
_LAUNCH_CHECK = """
const { chromium } = require('@playwright/test');
chromium.launch().then(b => b.close()).catch(e => { console.error(e.message); process.exit(1); });
"""


def _launch_error(output: str) -> str:
    """The informative line of a failed launch, not its full browser log."""
    lines = [line.strip() for line in output.splitlines() if line.strip()]
    for line in lines:
        if "error while loading shared libraries" in line or "Executable doesn't exist" in line:
            return line
    return lines[0] if lines else "unknown error"


def _require(condition: bool, reason: str) -> None:
    if condition:
        return
    if os.getenv("CI"):
        pytest.fail(f"GUI e2e prerequisite missing under CI: {reason}")
    pytest.skip(reason)


def test_playwright_gui_suite(run_sbs):
    npx = shutil.which("npx")
    _require(npx is not None, "npx not found - no node toolchain")
    _require(
        (UI_DIR / "node_modules" / "@playwright" / "test").is_dir(),
        "UI node_modules missing - run `make ui-build`",
    )
    _require(
        (ui_dist_dir() / "index.html").is_file(),
        "UI bundle not built - run `make ui-build`",
    )
    launch = subprocess.run(
        ["node", "-e", _LAUNCH_CHECK],
        cwd=UI_DIR,
        capture_output=True,
        text=True,
        timeout=120,
    )
    _require(
        launch.returncode == 0,
        "Playwright chromium cannot be launched - run `make ui-e2e-browsers`: "
        + _launch_error(launch.stderr or launch.stdout),
    )

    env = {**os.environ, "PLAYWRIGHT_BASE_URL": BASE_URL}
    result = subprocess.run(
        # `line` rather than the config's `html` reporter, whose report server
        # would otherwise be opened on failure and block the run.
        [npx, "playwright", "test", "--reporter=line"],
        cwd=UI_DIR,
        env=env,
        capture_output=True,
        text=True,
        timeout=900,
    )
    output = result.stdout + result.stderr
    assert result.returncode == 0, f"Playwright GUI suite failed:\n{output}"
    # Every spec seeds its own data, so a skip means a spec has regressed into
    # depending on the store's existing state.
    assert " skipped" not in output, f"Playwright GUI suite skipped specs:\n{output}"
