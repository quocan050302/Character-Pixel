"""Unit tests for the threshold-crossing event timeline model and repository/path security."""

from __future__ import annotations

import json
import math
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from character_pixel.config import (
    ConfigError,
    load_build_config,
    resolve_contained_path,
    validate_relative_posix_path,
)
from character_pixel.exporters.generic import ensure_relative_posix
from character_pixel.pipeline import build_character, validate_bundle
from character_pixel.preview.server import PathSecurityError, _resolve_confined
from tests.conftest import make_sprite_sheet


# ---------------------------------------------------------------------------
# Pure-Python reference model mirroring integrations/roblox/EventTimeline.luau
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class TimelineEvent:
    name: str
    frame: int


@dataclass(frozen=True)
class ClipDefinition:
    fps: float
    loop: bool
    frame_count: int
    hold: bool = False
    events: tuple[TimelineEvent, ...] = ()


@dataclass(frozen=True)
class FiredEventRecord:
    name: str
    frame: int
    sequence_id: int
    state_name: str
    loop_iteration: int


@dataclass
class StepResult:
    frame_index: int
    completed: bool
    holding: bool
    paused: bool
    sequence_id: int
    state_name: str | None
    fired_events: list[FiredEventRecord] = field(default_factory=list)


class EventTimelineModel:
    """Exact Python mirror of ``integrations/roblox/EventTimeline.luau``."""

    def __init__(self) -> None:
        self.state_name: str | None = None
        self.clip: ClipDefinition | None = None
        self.sequence_id: int = 0
        self.highest_accepted_sequence: int = 0
        self.speed: float = 1.0
        self.elapsed: float = 0.0
        self.frame_index: int = 0
        self.prev_frame_index: int = -1
        self.loop_iteration: int = 0
        self.paused: bool = False
        self.completed: bool = False
        self.holding: bool = False
        self._fired_keys: set[tuple[int, int, int]] = set()
        self._sorted_events: list[TimelineEvent] = []
        self.all_fired: list[FiredEventRecord] = []

    def _fire_crossed_events(
        self, prev_frame: int, curr_frame: int, out_records: list[FiredEventRecord]
    ) -> None:
        assert self.clip is not None and self.state_name is not None
        last_frame = max(0, self.clip.frame_count - 1)
        clamped_curr = min(curr_frame, last_frame)
        for event_idx, ev in enumerate(self._sorted_events):
            if 0 <= ev.frame <= last_frame:
                if prev_frame < ev.frame and clamped_curr >= ev.frame:
                    key = (self.sequence_id, self.loop_iteration, event_idx)
                    if key not in self._fired_keys:
                        self._fired_keys.add(key)
                        rec = FiredEventRecord(
                            name=ev.name,
                            frame=ev.frame,
                            sequence_id=self.sequence_id,
                            state_name=self.state_name,
                            loop_iteration=self.loop_iteration,
                        )
                        out_records.append(rec)
                        self.all_fired.append(rec)

    def play(
        self,
        state_name: str,
        clip: ClipDefinition,
        sequence_id: int,
        speed: float = 1.0,
    ) -> bool:
        if sequence_id <= self.highest_accepted_sequence:
            return False
        assert clip.frame_count >= 1 and clip.fps > 0
        self.highest_accepted_sequence = sequence_id
        self.sequence_id = sequence_id
        self.state_name = state_name
        self.clip = clip
        self.speed = max(0.0, float(speed))
        self.elapsed = 0.0
        self.frame_index = 0
        self.prev_frame_index = -1
        self.loop_iteration = 0
        self.paused = False
        self.completed = False
        self.holding = False
        self._fired_keys.clear()
        self._sorted_events = sorted(clip.events, key=lambda e: (e.frame, e.name))

        initial: list[FiredEventRecord] = []
        self._fire_crossed_events(-1, 0, initial)
        self.prev_frame_index = 0
        return True

    def pause(self) -> None:
        self.paused = True

    def resume(self) -> None:
        self.paused = False

    def step(self, dt: float) -> StepResult:
        fired: list[FiredEventRecord] = []
        if self.clip is None or self.state_name is None:
            return StepResult(0, True, False, self.paused, self.sequence_id, None, fired)
        if self.paused or self.completed or self.holding or dt <= 0 or self.speed <= 0:
            return StepResult(
                self.frame_index,
                self.completed,
                self.holding,
                self.paused,
                self.sequence_id,
                self.state_name,
                fired,
            )

        last_frame = self.clip.frame_count - 1
        frame_dur = 1.0 / self.clip.fps
        clip_dur = self.clip.frame_count * frame_dur
        scaled_dt = dt * self.speed

        if self.clip.loop:
            remaining = self.elapsed + scaled_dt
            prev_frame = self.prev_frame_index
            safety = 0
            while remaining >= clip_dur and safety < 100:
                safety += 1
                self._fire_crossed_events(prev_frame, last_frame, fired)
                remaining -= clip_dur
                self.loop_iteration += 1
                prev_frame = -1
            wrapped = remaining % clip_dur
            curr_frame = min(last_frame, int(math.floor(wrapped / frame_dur)))
            self._fire_crossed_events(prev_frame, curr_frame, fired)
            self.elapsed = wrapped
            self.frame_index = curr_frame
            self.prev_frame_index = curr_frame
        else:
            next_elapsed = self.elapsed + scaled_dt
            raw_frame = int(math.floor(next_elapsed / frame_dur))
            reached_end = raw_frame >= last_frame or next_elapsed >= clip_dur
            curr_frame = min(last_frame, raw_frame)
            self._fire_crossed_events(self.prev_frame_index, curr_frame, fired)
            self.elapsed = min(next_elapsed, clip_dur)
            self.frame_index = curr_frame
            self.prev_frame_index = curr_frame
            if reached_end:
                if self.clip.hold:
                    self.frame_index = last_frame
                    self.holding = True
                    self.completed = True
                else:
                    self.completed = True

        return StepResult(
            self.frame_index,
            self.completed,
            self.holding,
            self.paused,
            self.sequence_id,
            self.state_name,
            fired,
        )


# ---------------------------------------------------------------------------
# Event timeline contract tests
# ---------------------------------------------------------------------------


def test_luau_event_timeline_encodes_threshold_crossing_contract(repo_root: Path) -> None:
    """EventTimeline.luau exists and implements threshold crossing (prevFrame < ev.frame and clampedCurr >= ev.frame)."""
    luau_path = repo_root / "integrations" / "roblox" / "EventTimeline.luau"
    assert luau_path.is_file()
    source = luau_path.read_text(encoding="utf-8")
    assert "prevFrame < ev.frame and clampedCurr >= ev.frame" in source
    assert "sequenceId <= self.highestAcceptedSequence" in source
    assert "self.holding = true" in source


def test_event_timeline_1x_and_2x_speed_never_misses_event() -> None:
    """At 1x and 2x speed (skipping exact frame 3), attack 'hit' fires exactly once."""
    attack = ClipDefinition(
        fps=12.0,
        loop=False,
        frame_count=6,
        events=(TimelineEvent("hit", 3),),
    )

    # 1x speed stepping 1 frame at a time
    tl_1x = EventTimelineModel()
    assert tl_1x.play("attack", attack, sequence_id=1, speed=1.0) is True
    fired_1x: list[FiredEventRecord] = []
    for _ in range(8):
        fired_1x.extend(tl_1x.step(1.0 / 12.0 + 1e-6).fired_events)
    assert [(e.name, e.frame) for e in fired_1x] == [("hit", 3)]
    assert tl_1x.completed is True

    # 2x speed stepping 2 frames per tick: 0 -> 2 -> 4 (skips exact equality f == 3!)
    tl_2x = EventTimelineModel()
    assert tl_2x.play("attack", attack, sequence_id=1, speed=2.0) is True
    r1 = tl_2x.step(1.0 / 12.0 + 1e-6)  # advances to frame 2
    assert r1.frame_index == 2
    assert r1.fired_events == []
    r2 = tl_2x.step(1.0 / 12.0 + 1e-6)  # advances to frame 4, crossing frame 3
    assert r2.frame_index == 4
    assert [(e.name, e.frame) for e in r2.fired_events] == [("hit", 3)]
    r3 = tl_2x.step(1.0 / 12.0 + 1e-6)  # finishes clip without double-firing
    assert r3.fired_events == []
    assert r3.completed is True
    assert len(tl_2x.all_fired) == 1


def test_event_timeline_large_dt_overshoot_pause_resume_and_sequence_rejection() -> None:
    """Handles huge dt overshoot, pause/resume, duplicate/stale seq rejection, and looping."""
    cast = ClipDefinition(
        fps=12.0,
        loop=False,
        frame_count=8,
        events=(TimelineEvent("charge", 2), TimelineEvent("release", 6)),
    )

    # Large dt overshoot past entire clip in a single tick
    tl = EventTimelineModel()
    assert tl.play("cast", cast, sequence_id=10, speed=1.0) is True
    overshoot = tl.step(5.0)
    assert overshoot.completed is True
    assert overshoot.frame_index == 7
    assert [(e.name, e.frame) for e in overshoot.fired_events] == [("charge", 2), ("release", 6)]
    # Subsequent ticks do not double-fire
    assert tl.step(1.0).fired_events == []

    # Duplicate and stale sequenceId rejection
    assert tl.play("cast", cast, sequence_id=10) is False
    assert tl.play("cast", cast, sequence_id=9) is False
    assert tl.sequence_id == 10

    # New higher sequenceId accepted; test pause / resume
    assert tl.play("cast", cast, sequence_id=11, speed=1.0) is True
    r_pre = tl.step(2.0 / 12.0 + 1e-6)  # crosses frame 2 ("charge")
    assert [(e.name, e.frame) for e in r_pre.fired_events] == [("charge", 2)]
    tl.pause()
    r_paused = tl.step(10.0)
    assert r_paused.paused is True
    assert r_paused.frame_index == 2
    assert r_paused.fired_events == []
    tl.resume()
    r_post = tl.step(4.0 / 12.0 + 1e-6)  # crosses frame 6 ("release"), no duplicate "charge"
    assert [(e.name, e.frame) for e in r_post.fired_events] == [("release", 6)]

    # Looping clip fires once per loop iteration across multi-cycle dt
    loop_clip = ClipDefinition(
        fps=10.0,
        loop=True,
        frame_count=4,
        events=(TimelineEvent("step", 2),),
    )
    assert tl.play("run", loop_clip, sequence_id=12, speed=1.0) is True
    # 1.1s at 10fps / 4 frames = 2.75 loops -> 3 crossings of frame 2 (iterations 0, 1, 2)
    r_loop = tl.step(1.1)
    assert [e.loop_iteration for e in r_loop.fired_events] == [0, 1, 2]


def test_event_timeline_defeat_final_hold() -> None:
    """Defeat clip with hold=True clamps permanently on final frame after completion."""
    defeat = ClipDefinition(fps=10.0, loop=False, hold=True, frame_count=6)
    tl = EventTimelineModel()
    assert tl.play("defeat", defeat, sequence_id=1) is True

    res_end = tl.step(1.0)
    assert res_end.frame_index == 5
    assert res_end.holding is True
    assert res_end.completed is True

    for _ in range(5):
        nxt = tl.step(0.5)
        assert nxt.frame_index == 5
        assert nxt.holding is True
        assert nxt.completed is True
        assert nxt.fired_events == []


# ---------------------------------------------------------------------------
# Security, cross-platform paths, CRLF config, and repo hygiene tests
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "bad_path",
    [
        "../etc/passwd",
        "sub/../../secret.png",
        "..\\..\\Windows\\win.ini",
        "/etc/passwd",
        "C:\\Windows\\System32\\cmd.exe",
        "assets\\raw\\sheet.png",
        "",
    ],
)
def test_path_traversal_and_unsafe_paths_rejected(tmp_path: Path, bad_path: str) -> None:
    """All path validators reject traversal, backslashes, drives, and absolute escapes."""
    with pytest.raises(ConfigError):
        validate_relative_posix_path(bad_path)

    with pytest.raises(ValueError):
        ensure_relative_posix(bad_path)

    if bad_path:
        with pytest.raises((ConfigError, PathSecurityError)):
            _resolve_confined(bad_path, [tmp_path])

    if bad_path and "\\" not in bad_path and not bad_path.startswith("C:"):
        with pytest.raises(ConfigError):
            resolve_contained_path(tmp_path, bad_path)


def test_spaces_unicode_paths_and_crlf_config_parsing(tmp_path: Path) -> None:
    """Pipeline builds cleanly under directories with spaces + Unicode and parses CRLF configs."""
    workspace = tmp_path / "Sprite Workspace 日本語 café"
    raw_dir = workspace / "assets" / "raw"
    raw_dir.mkdir(parents=True, exist_ok=True)

    sheet = make_sprite_sheet(2, 3, cell_w=96, cell_h=96, gutter=10, true_alpha=True)
    sheet_path = raw_dir / "hero_idle.png"
    sheet.save(sheet_path)

    cfg_obj: dict[str, Any] = {
        "id": "unicode_hero",
        "tier": "standard",
        "cell": [192, 192],
        "pivot": [96, 184],
        "key_color": "#00FF00",
        "states": {
            "idle": {
                "source": "assets/raw/hero_idle.png",
                "grid": "2x3",
                "frames": 6,
                "fps": 8,
                "loop": True,
            }
        },
    }
    cfg_path = workspace / "build_config.json"
    # Explicitly write Windows CRLF line endings
    crlf_text = json.dumps(cfg_obj, indent=2).replace("\n", "\r\n") + "\r\n"
    cfg_path.write_bytes(crlf_text.encode("utf-8"))

    cfg = load_build_config(cfg_path)
    assert cfg.id == "unicode_hero"
    assert len(cfg.states) == 1

    out_dir = workspace / "outputs" / "built bundle"
    res = build_character(cfg_path, out_dir, export_preview_artifacts=False, validate_output=True)
    assert res["ok"] is True
    assert res["total_frames"] == 6
    assert validate_bundle(out_dir).ok is True


def test_repo_has_no_symlinks_leaked_paths_or_secrets(repo_root: Path) -> None:
    """Tracked repository files contain zero symlinks, zero user home paths, and zero secrets."""
    proc = subprocess.run(
        ["git", "ls-files"],
        cwd=repo_root,
        capture_output=True,
        text=True,
        check=True,
    )
    tracked = [line.strip() for line in proc.stdout.splitlines() if line.strip()]
    assert len(tracked) > 0

    # Construct patterns dynamically so this test file itself never contains literal forbidden strings
    macos_home_re = re.compile("/" + r"Users/[A-Za-z0-9._-]+")
    win_home_re = re.compile(r"[A-Za-z]:\\" + r"Users")
    file_uri_re = re.compile("file:" + r"///")
    secret_patterns = [
        ("aws_key", re.compile("AKIA" + r"[0-9A-Z]{16}")),
        ("github_token", re.compile("gh" + r"[pousr]_[A-Za-z0-9_]{20,}")),
        ("google_api_key", re.compile("AIza" + r"[0-9A-Za-z\-_]{20,}")),
        ("openai_key", re.compile("sk-" + r"[A-Za-z0-9]{20,}")),
        ("private_key", re.compile("BEGIN " + r"(?:RSA |EC |OPENSSH )?PRIVATE KEY")),
    ]
    binary_exts = {".png", ".gif", ".jpg", ".jpeg", ".webp", ".ico", ".pdf", ".zip"}

    violations: list[str] = []
    for rel in tracked:
        full = repo_root / rel
        if not full.exists():
            continue
        assert not full.is_symlink(), f"Symlink tracked in repo: {rel}"
        if full.suffix.lower() in binary_exts:
            continue
        try:
            text = full.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue

        if macos_home_re.search(text):
            violations.append(f"{rel}: macOS home path detected")
        if win_home_re.search(text):
            violations.append(f"{rel}: Windows home path detected")
        if file_uri_re.search(text):
            violations.append(f"{rel}: file URI detected")
        for name, pat in secret_patterns:
            if pat.search(text):
                violations.append(f"{rel}: secret pattern ({name}) detected")

    assert violations == [], f"Repository hygiene violations: {violations}"
