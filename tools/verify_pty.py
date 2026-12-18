#!/usr/bin/env python3
"""Replay anonymous CodexDeck TUI fixtures in a real pseudo-terminal."""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import pty
import re
import select
import signal
import struct
import subprocess
import sys
import tempfile
import termios
import time
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
ANSI_RE = re.compile(rb"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07]*(?:\x07|\x1b\\)|[@-_])")


def _read_available(
    fd: int,
    deadline: float,
    *,
    stop_tokens: tuple[str, ...] = (),
) -> bytes:
    chunks: list[bytes] = []
    while time.monotonic() < deadline:
        readable, _, _ = select.select([fd], [], [], 0.05)
        if not readable:
            continue
        try:
            chunk = os.read(fd, 65536)
        except OSError:
            break
        if not chunk:
            break
        chunks.append(chunk)
        if stop_tokens:
            plain = _plain(b"".join(chunks))
            if all(token in plain for token in stop_tokens):
                break
    return b"".join(chunks)


def _plain(data: bytes) -> str:
    return ANSI_RE.sub(b"", data).replace(b"\r", b"").decode("utf-8", "replace")


def run_fixture(case: dict[str, object]) -> dict[str, object]:
    with tempfile.TemporaryDirectory(prefix="codexdeck-pty-") as directory:
        return _run_fixture(case, Path(directory) / "state.jsonl")


def _read_state(path: Path) -> dict[str, object]:
    if not path.exists():
        return {}
    # The app appends records concurrently. Ignore a potentially incomplete final line.
    lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
    return next((json.loads(line) for line in reversed(lines) if line.endswith("\n")), {})


def _run_fixture(case: dict[str, object], state_path: Path) -> dict[str, object]:
    master, slave = pty.openpty()
    width = int(case["width"])
    height = int(case["height"])
    fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", height, width, 0, 0))
    environment = {**os.environ, "TERM": "xterm-256color", "PYTHONPATH": str(PROJECT_ROOT / "src")}
    environment["CODEXDECK_PTY_THREAD_HIERARCHY"] = "1" if case.get("thread_hierarchy") else "0"
    environment["CODEXDECK_PTY_STATE"] = str(state_path)
    process = subprocess.Popen(
        [sys.executable, str(PROJECT_ROOT / "tools/pty_fixture_app.py")],
        cwd=PROJECT_ROOT,
        env=environment,
        stdin=slave,
        stdout=slave,
        stderr=slave,
        close_fds=True,
    )
    os.close(slave)
    expected_tokens = tuple(str(token) for token in case["expected_tokens"])
    captured = _read_available(
        master,
        time.monotonic() + 5.0,
        stop_tokens=(expected_tokens[0],),
    )
    captured += _read_available(master, time.monotonic() + 0.5)
    observations = [_read_state(state_path)]
    for value in case["input_bytes"]:
        key = bytes.fromhex(str(value))
        os.write(master, key)
        # RichLog's End binding animates across the transcript before settling.
        captured += _read_available(master, time.monotonic() + (1.2 if key == b"\x1b[F" else 0.5))
        observations.append(_read_state(state_path))
    for resize in case.get("resize_sequence", []):
        resize_width = int(resize["width"])
        resize_height = int(resize["height"])
        fcntl.ioctl(
            master,
            termios.TIOCSWINSZ,
            struct.pack("HHHH", resize_height, resize_width, 0, 0),
        )
        process.send_signal(signal.SIGWINCH)
        captured += _read_available(master, time.monotonic() + 0.5)
        observations.append(_read_state(state_path))
    remaining = tuple(token for token in expected_tokens if token not in _plain(captured))
    if remaining:
        captured += _read_available(
            master,
            time.monotonic() + 5.0,
            stop_tokens=remaining,
        )
    captured += _read_available(master, time.monotonic() + 2.2)
    observations.append(_read_state(state_path))
    os.write(master, b"q")
    captured += _read_available(master, time.monotonic() + 1.0)
    try:
        process.wait(timeout=2.0)
    except subprocess.TimeoutExpired:
        process.terminate()
        process.wait(timeout=2.0)
    os.close(master)
    plain = _plain(captured)
    expected_tokens = list(expected_tokens)
    missing = [token for token in expected_tokens if token not in plain]
    unexpected = [str(token) for token in case.get("forbidden_tokens", []) if str(token) in plain]
    actual, conflicts = compare_observations(case, observations)
    visible = not missing and not unexpected and process.returncode == 0
    valid = visible and not conflicts
    return {
        "fixture_id": case["fixture_id"],
        "observed_at": time.time(),
        "terminal": {"width": width, "height": height, "term": "xterm-256color"},
        "resize_sequence": case.get("resize_sequence", []),
        "input_bytes": list(case["input_bytes"]),
        "expected_terminal_identity": case["expected_terminal_identity"],
        "expected_state": case["expected_state"],
        "observations": observations,
        "actual_state": {
            "expected_tokens_visible": not missing,
            "missing_tokens": missing,
            "unexpected_tokens": unexpected,
            "process_exit_code": process.returncode,
            "captured_bytes": len(captured),
            **actual,
        },
        "visibility_result": "PASS" if visible else "FAIL",
        "domain_correctness_result": "FAIL" if conflicts else "PASS",
        "conflicts": conflicts,
        "valid": valid,
    }


def compare_observations(case: dict, observations: list[dict]) -> tuple[dict, list[str]]:
    expected_steps = 2 + len(case["input_bytes"]) + len(case.get("resize_sequence", []))
    if len(observations) != expected_steps or not all(observations):
        return {}, ["missing widget state"]
    before, final = observations[-2:]
    actual = {key: final.get(key) for key in case["expected_state"]}
    actual.update({
        "focus_preserved": [state["focus"] for state in observations] == case["expected_focus"],
        "scroll_preserved": final["scroll_y"] == before["scroll_y"]
        and final["max_scroll_y"] > 0
        and (final["scroll_y"] == final["max_scroll_y"] if final["follow"]
             else 0 < final["scroll_y"] < final["max_scroll_y"]),
        "background_refresh": final["full_refreshes"] > before["full_refreshes"]
        and final["refresh_completed_at"] > before["refresh_completed_at"],
        "search_visible": any(state["search_visible"] and state["matches"] > 0
                              for state in observations),
    })
    if resizes := case.get("resize_sequence"):
        initial_scroll = observations[len(case["input_bytes"])]["scroll_y"]
        states = observations[-len(resizes)-1:-1]
        actual["resize_preserved"] = all(
            state["size"] == [resize["width"], resize["height"]]
            and state["selected_terminal"] == final["selected_terminal"]
            and 0 < state["scroll_y"] == initial_scroll < state["max_scroll_y"]
            for state, resize in zip(states, resizes, strict=True)
        )
    identity = {"session_id": final["selected_session"], "terminal_id": final["selected_terminal"],
                "process_id": final["process_id"], "workspace": final["workspace"]}
    actual["terminal_identity"] = identity
    conflicts = [key for key, expected in case["expected_state"].items() if actual[key] != expected]
    if identity != case["expected_terminal_identity"]:
        conflicts.append("terminal_identity")
    if final["visible_tab"] != "terminal-tab" or not final["terminal_visible"]:
        conflicts.append("terminal_visibility")
    return actual, conflicts


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--manifest",
        type=Path,
        default=PROJECT_ROOT / "tests/fixtures/pty_manifest.json",
    )
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
    results = [run_fixture(case) for case in manifest["cases"]]
    payload = {"schema_version": 1, "results": results}
    rendered = json.dumps(payload, ensure_ascii=False, indent=2)
    print(rendered)
    if args.output:
        args.output.write_text(rendered + "\n", encoding="utf-8")
    return 0 if all(result["valid"] for result in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
