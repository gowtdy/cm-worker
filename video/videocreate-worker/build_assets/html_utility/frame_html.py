# -*- coding: utf-8 -*-
"""Frame HTML build helpers for htmlvideo worker."""

from __future__ import annotations

import hashlib
import logging
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import uuid
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait

from html_utility.claude_cli import (
    CANCELLED_RC,
    TRUNCATED_RC,
    _ALLOWED_EFFORTS,
    _env_positive_int,
    _resolve_profile,
    run_claude,
    run_claude_result,
)
from html_utility.fonts import run_font_imports

STORYBOARD_FILENAME = "STORYBOARD.md"
FRAME_FILENAME = "frame.md"
HYPERFRAMES_JSON = "hyperframes.json"
INDEX_FILENAME = "index.html"
VIDEO_DIRECTION_HEADING = "## Video direction"
FRAME_PACKETS_DIR = os.path.join(".hyperframes", "frame-packets")
FRAME_PACKETS_ROLE = "_role.md"
STATUS_RE = re.compile(r"^- status:\s*(\w+)", re.MULTILINE)
_LOGGER = logging.getLogger(__name__)

# legacy path — only used when HTMLVIDEO_FRAME_HTML_DRIVER=0.
# Project-local worker agent definition. The orchestrator must dispatch frame
# workers as this agent type (never the built-in catch-all): on CLI >= 2.1.325
# the built-in agent path skips the CLAUDE_CODE_SUBAGENT_EFFORT default
# (binary: $cs() early-returns on source "built-in"), so the cap only holds
# for a non-built-in definition. The frontmatter effort pin is the primary
# lever; the env injection in build_frame_html() is the fallback (it applies
# to any non-built-in agent without an explicit effort).
FRAME_WORKER_AGENT_NAME = "frame-html-worker"
FRAME_WORKER_AGENT_MARKDOWN = """---
name: frame-html-worker
description: Per-frame worker for the aiflow-build-frame-html skill. Writes exactly one compositions/frames/<frame_id>.html from its dispatch packet (role file + frame packet + dispatch context), runs the frame-selfcheck gate, replies `done OK <frame_id>` or `fail <frame_id>: <reason>`. Never edits STORYBOARD.md, never touches other frames.
effort: high
---

You are one per-frame HTML worker. Your dispatch prompt is authoritative — read it fully, then build. The aiflow role document (`_role.md` in your packet) carries the complete contract.
"""


# legacy path — only used when HTMLVIDEO_FRAME_HTML_DRIVER=0.
def _ensure_frame_worker_agent(project_dir: str) -> str:
    """Write the project-local worker agent definition (idempotent,
    content-checked) so the orchestrator dispatches a non-built-in agent with
    pinned effort. Returns the agent file path.
    """
    agents_dir = os.path.join(project_dir, ".claude", "agents")
    os.makedirs(agents_dir, exist_ok=True)
    agent_path = os.path.join(agents_dir, f"{FRAME_WORKER_AGENT_NAME}.md")
    needs_write = True
    if os.path.isfile(agent_path):
        with open(agent_path, "r", encoding="utf-8") as f:
            needs_write = f.read() != FRAME_WORKER_AGENT_MARKDOWN
    if needs_write:
        with open(agent_path, "w", encoding="utf-8") as f:
            f.write(FRAME_WORKER_AGENT_MARKDOWN)
    return agent_path


# legacy path — only used when HTMLVIDEO_FRAME_HTML_DRIVER=0.
def _build_frame_html_prompt() -> str:
    return (
        """
/aiflow-build-frame-html

Work in this HyperFrames project directory. hyperframes.json, frame.md, and a
visually designed STORYBOARD.md (shot sequences + ## Video direction) already
exist — do not re-init, do not invent visual design, do not run audio, assemble
index, or render.

Follow the aiflow-build-frame-html skill and
../hyperframes-core/references/subagent-dispatch.md. Sketches were skipped
upstream — none on disk.

Hard constraints (do not violate):
1. You are the orchestrator ONLY. Never write or edit
   compositions/frames/*.html yourself — every frame HTML must come from a
   dispatched per-frame worker.
2. Before the first dispatch, list storyboard frames and the matching packets
   under .hyperframes/frame-packets/ (plus _role.md). One worker per frame.
3. Parallel fan-out: in the SAME turn, DISPATCH all frame workers at once
   (or in waves of the harness concurrency cap — never serial one-then-next
   unless the harness hard-caps active children). Do not merge frames into
   one worker.
4. WAIT on disk artifacts, not on harness completion text: a frame is done
   only when compositions/frames/<frame_id>.html exists. Missing file →
   re-dispatch that worker once, but with a convergence note appended (never
   the bare same prompt): tell it the prior attempt produced no frame — most
   likely its extended thinking was hard-truncated against the output cap —
   so it MUST write a minimal skeleton in its first 1–2 turns, then iterate
   with Edit; forbid single-turn marathon deliberation. Still missing after
   one re-dispatch → stop and report the failing frame id.
5. After each worker lands its HTML, mark that frame animated in
   STORYBOARD.md (you own storyboard status; workers never edit it).
6. Every frame-worker dispatch must use subagent_type "frame-html-worker" —
   the project-local agent definition (.claude/agents/frame-html-worker.md,
   effort pinned). Never dispatch frame workers as the built-in catch-all
   agent: built-ins bypass the per-worker effort cap on this CLI.

flow is automation → autonomous: proceed without waiting for confirmation.
Stop when the skill gate passes (every frame has compositions/frames/*.html
on disk and status: animated).
        """
    )

def _validate_frame_html_outputs(project_dir: str) -> str:
    storyboard_path = os.path.join(project_dir, STORYBOARD_FILENAME)
    if not os.path.isfile(storyboard_path):
        raise FileNotFoundError(f"STORYBOARD.md missing: {storyboard_path}")
    with open(storyboard_path, "r", encoding="utf-8") as f:
        content = f.read()
    statuses = STATUS_RE.findall(content)
    if not statuses:
        raise ValueError(f"STORYBOARD.md has no frame status lines: {storyboard_path}")
    not_animated = [s for s in statuses if s != "animated"]
    if not_animated:
        raise ValueError(
            f"STORYBOARD.md frames not all animated: {not_animated} "
            f"path:{storyboard_path}"
        )

    frames_dir = os.path.join(project_dir, "compositions", "frames")
    if not os.path.isdir(frames_dir):
        raise FileNotFoundError(f"compositions/frames missing: {frames_dir}")
    html_frames = [
        name for name in os.listdir(frames_dir) if name.endswith(".html")
    ]
    if not html_frames:
        raise FileNotFoundError(
            f"no compositions/frames/*.html after build-frame-html: {frames_dir}"
        )
  
    return frames_dir


def build_frame_html(
    project_dir: str,
    logger: logging.Logger,
) -> str:
    """
    Call /aiflow-build-frame-html via claude --print.

    ``project_dir`` is the HyperFrames project root and must already have
    ``hyperframes.json``, ``frame.md``, and visually designed ``STORYBOARD.md``.
    Runs ``frame-packets.mjs`` first (skill will not), then dispatches frame
    workers (driver or legacy orchestrator). Always assembles ``index.html``
    after either path succeeds. Raises on missing prerequisites, CLI failure,
    or gate failure. Returns the path to ``index.html``.
    """
    hyperframes_path = os.path.join(project_dir, HYPERFRAMES_JSON)
    frame_path = os.path.join(project_dir, FRAME_FILENAME)
    storyboard_path = os.path.join(project_dir, STORYBOARD_FILENAME)
    if not os.path.isfile(hyperframes_path):
        raise FileNotFoundError(f"hyperframes.json missing: {hyperframes_path}")
    if not os.path.isfile(frame_path):
        raise FileNotFoundError(f"frame.md missing: {frame_path}")
    if not os.path.isfile(storyboard_path):
        raise FileNotFoundError(f"STORYBOARD.md missing: {storyboard_path}")
    if os.path.getsize(storyboard_path) == 0:
        raise ValueError(f"STORYBOARD.md is empty: {storyboard_path}")
    with open(storyboard_path, "r", encoding="utf-8") as f:
        storyboard_text = f.read()
    if VIDEO_DIRECTION_HEADING not in storyboard_text:
        raise ValueError(
            f"STORYBOARD.md missing {VIDEO_DIRECTION_HEADING!r} "
            f"(needed from /aiflow-build-frame-visual): {storyboard_path}"
        )

    if _env_on(DRIVER_ENV):
        _build_frame_html_driver(project_dir, logger)
    else:
        prompt = _build_frame_html_prompt()
        # Effort cap for this skill's per-frame workers (the default "high"
        # tier; the env-level max drives 32k-token deliberation stalls on
        # ambiguous frames). Two layers: the project-local agent definition
        # pins it (primary), and this env var is the fallback — on CLI >=
        # 2.1.325 the built-in catch-all agent bypasses it, so the
        # orchestrator is instructed to dispatch the non-built-in
        # "frame-html-worker" agent above.
        _ensure_frame_worker_agent(project_dir)
        rc = run_claude(
            project_dir,
            prompt,
            logger,
            extra_env={"CLAUDE_CODE_SUBAGENT_EFFORT": "high"},
            skill="frame_html",
        )
        if rc != 0:
            raise RuntimeError(f"claude build-frame-html failed rc:{rc}")

    # Driver-owned font delivery. Workers write family names only; this
    # inserts the marked @import / brand @font-face before assemble.
    # Non-fatal: run_font_imports never raises (logger may be None).
    run_font_imports(project_dir, logger, scope="frames")
    _assemble_index(project_dir, logger)
    return _validate_frame_html_outputs(project_dir)

def build_frame_packets(
    logger: logging.Logger,
    project_dir: str,
    task_id: str = "",
) -> tuple[int, str]:
    ret = 0
    msg = "ok"

    script_path = f'/app/scripts/frame-packets.mjs'
    if not os.path.exists(script_path):
        ret = 1
        msg = f"script_path:{script_path} not found"
        logger.error(f"build_frame_packets task_id:{task_id} {msg}")
        return ret, msg

    cmd = [
        "node",
        script_path,
        "--project",
        str(project_dir),
        "--storyboard",
        f"{project_dir}/STORYBOARD.md",
    ]
    logger.info("+ %s", " ".join(cmd))
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        ret = 1
        msg = f"cmd:{' '.join(cmd)}, returncode:{proc.returncode}, stdout:{proc.stdout}, stderr:{proc.stderr}"
        logger.error(f"build_frame_packets task_id:{task_id} {msg}")
        return ret, msg

    packets_dir = os.path.join(project_dir, FRAME_PACKETS_DIR)
    role_path = os.path.join(packets_dir, FRAME_PACKETS_ROLE)
    if not os.path.isdir(packets_dir):
        ret = 1
        msg = f"frame-packets dir missing: {packets_dir}"
        logger.error(f"build_frame_packets task_id:{task_id} {msg}")
        return ret, msg
    if not os.path.isfile(role_path):
        ret = 1
        msg = f"frame-packets _role.md missing: {role_path}"
        logger.error(f"build_frame_packets task_id:{task_id} {msg}")
        return ret, msg
    return ret, msg

def build_index_html(
    logger: logging.Logger,
    project_dir: str,
    task_id: str = "",
) -> tuple[int, str]:
    ret = 0
    msg = "ok"

    script_path = f'/app/scripts/assemble-index.mjs'
    if not os.path.exists(script_path):
        ret = 1
        msg = f"script_path:{script_path} not found"
        logger.error(f"build_frame_packets task_id:{task_id} {msg}")
        return ret, msg
    cmd = [
        "node",
        script_path,
        "--videodir", project_dir]
    logger.info("+ %s", " ".join(cmd))
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        ret = 1
        msg = f"cmd:{' '.join(cmd)}, returncode:{proc.returncode}, stdout:{proc.stdout}, stderr:{proc.stderr}"
        logger.error(f"build_frame_packets task_id:{task_id} {msg}")
        return ret, msg
    
    index_path = os.path.join(project_dir, INDEX_FILENAME)
    if not os.path.isfile(index_path):
        ret = 1
        msg = f"index.html missing: {index_path}"
        logger.error(f"build_frame_packets task_id:{task_id} {msg}")
        return ret, msg
    return ret, msg


SKELETON_MARK = "skeleton-v1"
DRIVER_ENV = "HTMLVIDEO_FRAME_HTML_DRIVER"
SKELETON_ENV = "HTMLVIDEO_FRAME_HTML_SKELETON"
# P0-3 (2026-11-25): 1-turn text-out mode (default ON; =0 rolls back to Read+Write tools).
# Inlines the skeleton into the prompt, runs with --tools "" (when recipes are
# inlined), extracts <template>…</template> from the reply, writes disk, and runs
# frame-selfcheck — eliminating T1 Read(skeleton) and T3 done OK (~60% uncached input).
TEXT_OUT_ENV = "HTMLVIDEO_FRAME_HTML_TEXT_OUT"
# 2026-11-26: 1 turn ONLY — on Qianfan adaptive-thinking (omitted/unsigned), a
# Turn-1 cap hit followed by Claude Code's Turn-2 auto-resume drops 100% of
# Turn-1 thinking and re-runs from scratch at the same cap. Failing fast on Turn
# 1 returns TRUNCATED_RC so the driver immediately escalates to 64000 / slim fallback.
TEXT_OUT_MAX_TURNS = 1
_TEMPLATE_RE = re.compile(r"<template\b[^>]*>[\s\S]*?</template>", re.I)
DISPATCH_SUFFIX = ".dispatch.md"
# Bounded model→selfcheck loop per frame (default 3 attempts). Driver runs
# frame-selfcheck after each worker return; FAIL findings go into the next
# prompt. Never unbounded — HTMLVIDEO_FRAME_HTML_MAX_ATTEMPTS overrides.
DEFAULT_MAX_ATTEMPTS = 3
DEFAULT_MAX_WORKERS = 16
DEFAULT_REPAIR_ROUNDS = 1  # assemble repair; HTMLVIDEO_FRAME_HTML_REPAIR_ROUNDS overrides
# Kept as alias for older tests/docs that counted "1 retry".
MAX_RETRY_ROUNDS = DEFAULT_MAX_ATTEMPTS - 1
FRAME_SELFCHECK_SCRIPT = "/app/scripts/frame-selfcheck.mjs"
# Per-frame pipeline (default) vs. legacy wave barrier (WAVE_MODE=1 rollback).
WAVE_MODE_ENV = "HTMLVIDEO_FRAME_HTML_WAVE_MODE"
# No new attempt is submitted once the stage has run this long (seconds).
STAGE_DEADLINE_ENV = "HTMLVIDEO_FRAME_HTML_STAGE_DEADLINE"
DEFAULT_STAGE_DEADLINE = 2400
# Kill a worker whose turn hit the output cap with thinking only (rc 125) and
# re-dispatch it with TRUNC_RETRY_MAX_OUTPUT.
TRUNC_KILL_ENV = "HTMLVIDEO_FRAME_HTML_TRUNC_KILL"
TRUNC_RETRY_MAX_OUTPUT = "64000"
# rc 124/125 with a changed, selfcheck-clean file → short finish pass.
SALVAGE_ENV = "HTMLVIDEO_FRAME_HTML_SALVAGE"
SALVAGE_MAX_OUTPUT = "16000"
SALVAGE_MAX_TURNS = 10
SALVAGE_TIMEOUT = 300
# P2-4: driver-level cap/effort override for every normal worker attempt
# (salvage/degraded/phase-A keep their own caps). Unset = frame_html profile
# default (64000 cap / high effort). medium×64000 A/B procedure:
# docs/2026-11-22-frame-html-effort-medium-ab.md (do not lower the cap).
MAX_OUTPUT_ENV = "HTMLVIDEO_FRAME_HTML_MAX_OUTPUT"
EFFORT_ENV = "HTMLVIDEO_FRAME_HTML_EFFORT"
# P2-2: attempt 1 split into Phase A (style + body) → Phase B (script).
# Default OFF (explicit 1 enables): on the single-request-marathon backend
# A+B pays two cold starts for no thinking saved.
TWO_PHASE_ENV = "HTMLVIDEO_FRAME_HTML_TWO_PHASE"
TWO_PHASE_A_MAX_OUTPUT = "24000"
TWO_PHASE_A_MAX_TURNS = 20
# P2-3: hedge any slow frame independently when it shows no Write after HEDGE_AFTER s.
HEDGE_ENV = "HTMLVIDEO_FRAME_HTML_HEDGE"
HEDGE_AFTER_ENV = "HTMLVIDEO_FRAME_HTML_HEDGE_AFTER"
LONG_FRAME_HEDGE_AFTER_ENV = "HTMLVIDEO_FRAME_HTML_LONG_HEDGE_AFTER"
HEDGE_MAX_OUTPUT_ENV = "HTMLVIDEO_FRAME_HTML_HEDGE_MAX_OUTPUT"
MAX_HEDGES_ENV = "HTMLVIDEO_FRAME_HTML_MAX_HEDGES"
HEDGE_EFFORT_ENV = "HTMLVIDEO_FRAME_HTML_HEDGE_EFFORT"
SLIM_KEEP_SNIPPETS_ENV = "HTMLVIDEO_FRAME_HTML_SLIM_KEEP_SNIPPETS"
DEFAULT_HEDGE_AFTER = 80
DEFAULT_LONG_FRAME_HEDGE_AFTER = 100
LONG_FRAME_DURATION_THRESHOLD_S = 12.0
DEFAULT_MAX_HEDGES = 9
DEFAULT_HEDGE_EFFORT = "low"
HEDGE_POLL_SECONDS = 5
HEDGE_DIR = os.path.join(".hyperframes", "hedge")
# Cross-frame prefix KV cache warm-up + launch stagger (2026-12-16 P1-2):
# CLI cold startup takes ~1.2-1.5s before sending HTTP; 4.8s head-start gives
# Qianfan ~3.3s for Prefill + KV commit, then 0.45s stagger prevents sibling bursts.
FRAME_HTML_WARMUP_ENV = "HTMLVIDEO_FRAME_HTML_WARMUP_SECONDS"
PREFIX_WARMUP_ENV = "HTMLVIDEO_PREFIX_WARMUP_SECONDS"
FRAME_HTML_STAGGER_ENV = "HTMLVIDEO_FRAME_HTML_STAGGER_SECONDS"
DEFAULT_PREFIX_WARMUP_SECONDS = 4.8
DEFAULT_LAUNCH_STAGGER_SECONDS = 0.45
# A hedge races a stripped minimal-motion fallback at low effort, bounded to
# 32000 output cap / 240s so 22k+ thinking does not trigger mid-output splits
# or edge timeouts (6b0edeb0 P0-2). Rollback: HTMLVIDEO_FRAME_HTML_HEDGE_MAX_OUTPUT=24000.
HEDGE_MAX_OUTPUT = "32000"
HEDGE_MAX_TURNS = 30
HEDGE_TIMEOUT = 240
# P2-5: retries started with < DEGRADE_WINDOW s left before the stage deadline
# use the minimal-motion prompt.
DEGRADE_ENV = "HTMLVIDEO_FRAME_HTML_DEGRADE"
DEGRADE_WINDOW_ENV = "HTMLVIDEO_FRAME_HTML_DEGRADE_WINDOW"
DEFAULT_DEGRADE_WINDOW = 600
DEGRADE_MAX_OUTPUT = "32000"
DEGRADE_MAX_TURNS = 30
DEGRADE_MIN_TIMEOUT = 300
RECIPES_SNIPPET_HEADING = "## Rule recipes (snippets)"
RECIPES_FULL_HEADING = "## Rule recipes (full)"
# Line-start only: the rule card mentions these headings in backticks.
_RECIPES_HEADING_RE = re.compile(r"^## Rule recipes \((snippets|full)\)[ \t]*$", re.M)
RICH_SKELETON_MARK = f"{SKELETON_MARK} (rich)"
CUT_CATALOG_PATH = os.path.normpath(os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "..", "skills",
    "aiflow-build-frame-html", "references", "cut-catalog.md"))


def _env_on(name, default=True):
    raw = os.environ.get(name, "").strip().lower()
    if not raw:
        return default
    return raw not in ("0", "false", "off", "no")


def _frame_ids(project_dir):
    pkt = os.path.join(project_dir, FRAME_PACKETS_DIR)
    return sorted(
        name[:-3] for name in os.listdir(pkt)
        if name.endswith(".md") and name != FRAME_PACKETS_ROLE
        and not name.endswith(DISPATCH_SUFFIX)
    )


_DATA_DURATION_RE = re.compile(r'\bdata-duration="([0-9]+(?:\.[0-9]+)?)"')
_PACKET_DURATION_RE = re.compile(r"^\s*-\s+duration:\s*([0-9]+(?:\.[0-9]+)?)\s*s?\b", re.M)


def _frame_duration_seconds(project_dir: str, frame_id: str) -> float | None:
    """Return this frame's target duration in seconds from its HTML skeleton or packet."""
    for path, pat in (
        (_frame_path(project_dir, frame_id), _DATA_DURATION_RE),
        (os.path.join(project_dir, FRAME_PACKETS_DIR, f"{frame_id}.md"), _PACKET_DURATION_RE),
    ):
        try:
            with open(path, encoding="utf-8") as f:
                m = pat.search(f.read(4096))
            if m:
                val = float(m.group(1))
                if val > 0:
                    return val
        except (OSError, ValueError):
            continue
    return None


def _effective_hedge_after(
    frame_duration_s: float | None,
    base_hedge_after: int,
    long_hedge_after: int = DEFAULT_LONG_FRAME_HEDGE_AFTER,
    explicit_base_env: bool = False,
) -> int:
    """Scale hedge timeout upward for long frames (>12s) unless explicitly pinned via env."""
    if explicit_base_env:
        return base_hedge_after
    if frame_duration_s is not None and frame_duration_s > LONG_FRAME_DURATION_THRESHOLD_S:
        return max(base_hedge_after, long_hedge_after)
    return base_hedge_after


def _is_rich_skeleton(project_dir: str, frame_id: str) -> bool:
    try:
        with open(_frame_path(project_dir, frame_id), encoding="utf-8") as f:
            return RICH_SKELETON_MARK in f.read(400)
    except OSError:
        return False


def _load_dispatch_text(project_dir: str, frame_id: str) -> str:
    path = os.path.join(
        project_dir, FRAME_PACKETS_DIR, f"{frame_id}{DISPATCH_SUFFIX}")
    if not os.path.isfile(path):
        raise FileNotFoundError(f"missing dispatch doc: {path}")
    with open(path, encoding="utf-8") as f:
        return f.read()


_SLIM_DROP_SECTION_RE = re.compile(
    r"\n## (?:Selected blueprint|Rule index)\b[^\n]*\n[\s\S]*?(?=\n## |\Z)"
)
_SLIM_RECIPES_SECTION_RE = re.compile(
    r"\n(## Rule recipes \((?:snippets|full)\)[ \t]*)\n[\s\S]*?(?=\n## |\Z)"
)
_SLIM_FULL_RECIPES_SECTION_RE = re.compile(
    r"\n(## Rule recipes \(full\)[ \t]*)\n[\s\S]*?(?=\n## |\Z)"
)


def _minimal_dispatch_text(dispatch_text: str, keep_snippets: bool = True) -> str:
    """Strip heavy per-frame blueprint + recipe sections for hedge/degraded fallbacks.

    Preserves the entire shared prefix before `# Dispatch: <fid>` AND keeps the
    `## Rule recipes (snippets|full)` heading as a 1-line stub so `_recipes_mode`
    (and therefore the prompt prefix before `## Dispatch`) stays 100% byte-identical
    for KV prefix cache hits while shedding ~12-20KB of complex blueprint prose.
    When ``keep_snippets`` is True (P1-4, default ON), compact `## Rule recipes
    (snippets)` (~1.5-3KB of core GSAP/DOM patterns) are retained so low-effort
    hedges do not invent broken DOM/GSAP syntax; only `## Rule recipes (full)` is
    stubbed.
    """
    anchor = "\n# Dispatch:"
    idx = dispatch_text.find(anchor)
    if idx == -1:
        head, tail = "", dispatch_text
    else:
        head, tail = dispatch_text[:idx], dispatch_text[idx:]
    tail = _SLIM_DROP_SECTION_RE.sub("", tail)
    recipe_re = _SLIM_FULL_RECIPES_SECTION_RE if keep_snippets else _SLIM_RECIPES_SECTION_RE
    tail = recipe_re.sub(
        r"\n\1\n\n> (Omitted in minimal-motion fallback — use simple GSAP `fromTo` rise/fade/scale-pop tweens directly; do NOT Read any file.)\n",
        tail,
    )
    return head + tail


def _recipes_mode(dispatch_text: str) -> str | None:
    """``"full"`` / ``"snippets"`` when the dispatch carries a real line-start
    recipes heading, else ``None`` (index-only)."""
    modes = {m.group(1) for m in _RECIPES_HEADING_RE.finditer(dispatch_text)}
    if "full" in modes:
        return "full"
    return "snippets" if "snippets" in modes else None


def _read_skeleton_text(workdir: str | None, frame_id: str) -> str:
    if not workdir:
        return ""
    try:
        with open(_frame_path(workdir, frame_id), encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return ""


_ROOT_DIV_RE = re.compile(r"<div\b[^>]*\bid=[\"']root[\"'][^>]*>", re.IGNORECASE)
_SCRIPT_CLOSE_RE = re.compile(r"</script\s*>", re.IGNORECASE)
_TEMPLATE_CLOSE_RE = re.compile(r"</template\s*>", re.IGNORECASE)


def _extract_template_html(text: str | None) -> str | None:
    """Extract the complete `<template>…</template>` fragment from a text-out reply.

    Layer-1 continuation fallback (6b0edeb0 P0-2): if `claude --print --output-format
    json` auto-continued after `max_tokens` and dropped the opening `<template>` line
    (or trailing `</template>`), recover a complete `<div id="root"...>…</script>`
    payload and re-wrap it in `<template>…</template>`. Downstream `_normalize_frame_html`
    + `frame-selfcheck.mjs` still enforce full structural validity.
    """
    if not text:
        return None
    m = _TEMPLATE_RE.search(text)
    if m:
        return m.group(0).strip()
    root_m = _ROOT_DIV_RE.search(text)
    if not root_m:
        return None
    tail = text[root_m.start():]
    script_closes = list(_SCRIPT_CLOSE_RE.finditer(tail))
    if not script_closes:
        return None
    last_script_end = script_closes[-1].end()
    tpl_close = _TEMPLATE_CLOSE_RE.search(tail, last_script_end)
    if tpl_close:
        body = tail[:tpl_close.end()].strip()
        return f"<template>\n{body}"
    body = tail[:last_script_end].strip()
    return f"<template>\n{body}\n</template>"


_STYLE_BLOCK_RE = re.compile(r"(<style\b[^>]*>)([\s\S]*?)(</style>)", re.IGNORECASE)
_INLINE_SCRIPT_BLOCK_RE = re.compile(
    r"(<script\b(?![^>]*\bsrc=)[^>]*>)([\s\S]*?)(</script>)", re.IGNORECASE
)
_CSS_DIGIT_SEL_RE = re.compile(
    r"(^|[ \t{},>+~():])([#.])([0-9]{1,2}[-_][A-Za-z][A-Za-z0-9_-]*)", re.MULTILINE
)
_JS_STR_DIGIT_SEL_RE = re.compile(
    r"(^|[\s,>+~():])([#.])([0-9]{1,2}[-_][A-Za-z][A-Za-z0-9_-]*)"
)
_CSS_COMMENT_OR_CODE_RE = re.compile(r"/\*[\s\S]*?\*/", re.MULTILINE)
_JS_TOKEN_RE = re.compile(
    r"/\*[\s\S]*?\*/|(?<!:)//[^\n]*|\"(?:\\.|[^\"\\\n])*\"|'(?:\\.|[^'\\\n])*'|`(?:\\.|[^`\\])*`"
)
_PURE_SCALE_DECL_RE = re.compile(
    r"([ \t]*\btransform\s*:\s*(?:scale|scaleX|scaleY)\s*\([^;)]+\)\s*;?[ \t]*)",
    re.IGNORECASE,
)


def _rewrite_digit_led_selectors(html: str) -> tuple[str, int]:
    """Deterministically rewrite CSS/JS digit-led selectors (`#07-x`, `.07-x`)
    to valid attribute selectors (`[id="07-x"]`, `[class~="07-x"]`), preserving
    comments, hex colors (`#1E1E1E`), decimals, and `getElementById("07-x")`.
    """
    count = 0

    def _fix_css_chunk(chunk: str) -> str:
        nonlocal count

        def _rep(m):
            nonlocal count
            count += 1
            pre, sig, tok = m.group(1), m.group(2), m.group(3)
            attr = "id" if sig == "#" else "class~"
            return f'{pre}[{attr}="{tok}"]'

        return _CSS_DIGIT_SEL_RE.sub(_rep, chunk)

    def _fix_style(m):
        open_tag, body, close_tag = m.group(1), m.group(2), m.group(3)
        out, pos = [], 0
        for cm in _CSS_COMMENT_OR_CODE_RE.finditer(body):
            out.append(_fix_css_chunk(body[pos:cm.start()]))
            out.append(cm.group(0))
            pos = cm.end()
        out.append(_fix_css_chunk(body[pos:]))
        return open_tag + "".join(out) + close_tag

    def _fix_script(m):
        nonlocal count
        open_tag, body, close_tag = m.group(1), m.group(2), m.group(3)

        def _tok_rep(tm):
            nonlocal count
            tok = tm.group(0)
            if tok[0] not in ("'", '"', "`"):
                return tok
            q = tok[0]
            inner_q = "'" if q == '"' else '"'
            inner = tok[1:-1]

            def _srep(sm):
                nonlocal count
                count += 1
                pre, sig, name = sm.group(1), sm.group(2), sm.group(3)
                attr = "id" if sig == "#" else "class~"
                return f"{pre}[{attr}={inner_q}{name}{inner_q}]"

            new_inner = _JS_STR_DIGIT_SEL_RE.sub(_srep, inner)
            return q + new_inner + q

        return open_tag + _JS_TOKEN_RE.sub(_tok_rep, body) + close_tag

    next_html = _STYLE_BLOCK_RE.sub(_fix_style, html)
    next_html = _INLINE_SCRIPT_BLOCK_RE.sub(_fix_script, next_html)
    return next_html, count


def _strip_redundant_css_scale_transforms(html: str) -> tuple[str, int]:
    """Strip pure `transform: scale|scaleX|scaleY(...)` in `<style>` when an
    inline `<script>` already initializes/animates scale on the same simple
    selector via `tl/gsap.(set|to|fromTo)` (mirrors known-failures.mjs).
    """
    script_parts = "\n".join(m.group(2) for m in _INLINE_SCRIPT_BLOCK_RE.finditer(html))
    if not script_parts:
        return html, 0
    count = 0

    def _fix_style(m):
        nonlocal count
        open_tag, body, close_tag = m.group(1), m.group(2), m.group(3)

        def _rule_rep(rm):
            nonlocal count
            sel, decls = rm.group(1).strip(), rm.group(2)
            t_m = re.search(r"\btransform\s*:\s*([^;]+)", decls, re.IGNORECASE)
            if not t_m:
                return rm.group(0)
            t_val = t_m.group(1).strip()
            if not re.fullmatch(r"(?:scale|scaleX|scaleY)\s*\([^)]+\)", t_val, re.IGNORECASE):
                return rm.group(0)
            esc = re.escape(sel)
            gsap_owns = re.search(
                rf"\b(?:tl|gsap)\.(?:set|to|fromTo)\s*\(\s*[\"'][^\"']*{esc}(?![A-Za-z0-9_-])[^\"']*[\"']\s*,\s*\{{[^}}]*\b(?:scale|scaleX|scaleY)\s*:",
                script_parts,
            )
            if not gsap_owns:
                return rm.group(0)
            cleaned = _PURE_SCALE_DECL_RE.sub(" ", decls)
            if cleaned == decls:
                return rm.group(0)
            count += 1
            return f"{rm.group(1)}{{{cleaned}}}"

        next_body = re.sub(
            r"([#.][A-Za-z_-][A-Za-z0-9_-]*\s*)\{([^{}]+)\}", _rule_rep, body
        )
        return open_tag + next_body + close_tag

    next_html = _STYLE_BLOCK_RE.sub(_fix_style, html)
    return next_html, count


_DEGENERATE_FROMTO_RE = re.compile(r"\b(tl|timeline|gsap)\.fromTo\s*\(")
_ZERO_POS_RE = re.compile(r"^(?:0(?:\.0+)?|['\"](?:0|scene1)['\"])$")
_IGNORED_TWEEN_KEYS = frozenset({"duration", "ease", "immediateRender", "delay"})


def _parse_flat_js_object(obj_src: str) -> dict[str, str] | None:
    """Parse a flat JS object literal `{ k: v, ... }` into normalized pairs.

    Returns None if the object contains nested objects/arrays/functions or
    syntax we should not touch.
    """
    s = (obj_src or "").strip()
    if not (s.startswith("{") and s.endswith("}")):
        return None
    inner = s[1:-1].strip()
    if not inner:
        return None
    parts: list[str] = []
    cur: list[str] = []
    in_str: str | None = None
    i = 0
    while i < len(inner):
        ch = inner[i]
        if in_str:
            cur.append(ch)
            if ch == "\\" and i + 1 < len(inner):
                i += 1
                cur.append(inner[i])
            elif ch == in_str:
                in_str = None
            i += 1
            continue
        if ch in ("'", '"', "`"):
            in_str = ch
            cur.append(ch)
        elif ch in ("{", "}", "[", "]", "(", ")"):
            return None
        elif ch == ",":
            parts.append("".join(cur).strip())
            cur = []
        else:
            cur.append(ch)
        i += 1
    if cur:
        tail = "".join(cur).strip()
        if tail:
            parts.append(tail)
    pairs: dict[str, str] = {}
    for p in parts:
        if ":" not in p:
            return None
        k, v = p.split(":", 1)
        k = k.strip().strip("'\"")
        v = v.strip()
        if not k or not v:
            return None
        if len(v) >= 2 and v[0] == v[-1] and v[0] in ("'", '"'):
            v = f'"{v[1:-1]}"'
        pairs[k] = v
    return pairs or None


def _rewrite_degenerate_delayed_fromto(html: str) -> tuple[str, int]:
    """Rewrite delayed degenerate `tl.fromTo(target, {P: X}, {P: X, duration: ...}, pos)`
    (identical property values in `from` and `to`) into `tl.set(target, {P: X}, pos)`.

    Prevents `immediateRender: true` from leaking states like `line-through` at t=0
    without touching genuine `0 -> 1` delayed entrance tweens (6b0a4a1a F4).
    """
    count = 0

    def _fix_script(m):
        nonlocal count
        open_tag, body, close_tag = m.group(1), m.group(2), m.group(3)
        out: list[str] = []
        cursor = 0
        for fm in _DEGENERATE_FROMTO_RE.finditer(body):
            if fm.start() < cursor:
                continue
            start_idx = fm.end()
            depth = 1
            in_str: str | None = None
            args: list[str] = []
            arg_start = start_idx
            i = start_idx
            while i < len(body) and depth > 0:
                ch = body[i]
                if in_str:
                    if ch == "\\":
                        i += 2
                        continue
                    if ch == in_str:
                        in_str = None
                    i += 1
                    continue
                if ch in ("'", '"', "`"):
                    in_str = ch
                elif ch in ("(", "{", "["):
                    depth += 1
                elif ch in (")", "}", "]"):
                    depth -= 1
                    if depth == 0:
                        args.append(body[arg_start:i].strip())
                        break
                elif ch == "," and depth == 1:
                    args.append(body[arg_start:i].strip())
                    arg_start = i + 1
                i += 1
            if depth != 0 or len(args) != 4:
                continue
            target_arg, from_arg, to_arg, pos_arg = args
            if _ZERO_POS_RE.match(pos_arg.strip()):
                continue
            if "immediateRender" in from_arg or "immediateRender" in to_arg:
                continue
            from_pairs = _parse_flat_js_object(from_arg)
            to_pairs = _parse_flat_js_object(to_arg)
            if not from_pairs or not to_pairs:
                continue
            to_props = {k: v for k, v in to_pairs.items() if k not in _IGNORED_TWEEN_KEYS}
            if from_pairs == to_props:
                out.append(body[cursor:fm.start()])
                out.append(f"{fm.group(1)}.set({target_arg}, {from_arg}, {pos_arg})")
                cursor = i + 1
                count += 1
        out.append(body[cursor:])
        return open_tag + "".join(out) + close_tag

    next_html = _INLINE_SCRIPT_BLOCK_RE.sub(_fix_script, html)
    return next_html, count


_BLOCK_ARIA_HIDDEN_RE = re.compile(
    r"(<(?:div|section|article|main|aside|header|footer)\b)([^>]*?)(\s+aria-hidden\s*=\s*[\"']true[\"'])([^>]*>)",
    re.IGNORECASE,
)
_STAGE_CARD_RULE_RE = re.compile(r"(#stage-card\s*\{)([^{}]+)(\})", re.IGNORECASE)
_BG_DECL_RE = re.compile(r"(?:^|(?<=;))\s*background(?:-color)?\s*:[^;]+;?", re.IGNORECASE)
_COLOR_DECL_RE = re.compile(r"(?:^|(?<=;))\s*color\s*:([^;]+);?", re.IGNORECASE)
_BORDER_COLOR_DECL_RE = re.compile(r"(?:^|(?<=;))\s*border-color\s*:([^;]+);?", re.IGNORECASE)
_HEX_COLOR_RE = re.compile(r"#([0-9a-fA-F]{3}|[0-9a-fA-F]{6})\b")
_RGBA_COLOR_RE = re.compile(r"rgba?\s*\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)", re.IGNORECASE)
_HF_RUNTIME_BLOCK_RE = re.compile(r"/\*\s*hf-runtime-start\s*\*/[\s\S]*?/\*\s*hf-runtime-end\s*\*/")
_SIMPLE_QUOTED_SEL_RE = re.compile(r"^(['\"])([#.][A-Za-z0-9_.\s#-]+)\1$")
_GSAP_SINGLE_SEL_RE = re.compile(
    r"(\b(?:tl|timeline|gsap)\.(?:to|from|fromTo|set)\s*\(\s*)(['\"])([#.])([A-Za-z_-][A-Za-z0-9_-]*)\2"
)
_GSAP_ARRAY_SEL_RE = re.compile(
    r"(\b(?:tl|timeline|gsap)\.(?:to|from|fromTo|set)\s*\(\s*\[)([^\]]+)(\])"
)
_GSAP_QUOTED_SINGLE_TOKEN_RE = re.compile(r"(['\"])([#.])([A-Za-z_-][A-Za-z0-9_-]*)\1")
_ADD_LABEL_RE = re.compile(
    r"\b(?:tl|timeline)\.addLabel\s*\(\s*['\"]([^'\"]+)['\"]\s*,\s*([0-9]+(?:\.[0-9]+)?)\s*\)"
)
_ANY_GSAP_CALL_RE = re.compile(
    r"\b(?:tl|timeline|gsap)\.(to|from|fromTo|set)\s*\("
)


def _color_luminance(val: str) -> float | None:
    """Return approximate sRGB luminance [0..1] for hex/rgb/white/black, or None."""
    if not val:
        return None
    low = val.strip().lower()
    if low == "white":
        return 1.0
    if low == "black":
        return 0.0
    hm = _HEX_COLOR_RE.search(low)
    if hm:
        h = hm.group(1)
        if len(h) == 3:
            r, g, b = (int(c * 2, 16) for c in h)
        else:
            r, g, b = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
        return (0.299 * r + 0.587 * g + 0.114 * b) / 255.0
    rm = _RGBA_COLOR_RE.search(low)
    if rm:
        r, g, b = int(rm.group(1)), int(rm.group(2)), int(rm.group(3))
        return (0.299 * r + 0.587 * g + 0.114 * b) / 255.0
    return None


def _fix_swapped_id_class_selectors(html: str) -> tuple[str, int]:
    """Deterministically fix swapped `#foo` / `.foo` single selectors in GSAP calls
    when the target exists in `<template>` DOM under the opposite prefix
    (2026-12-16 P0-3, fixes Run 4 F3 `#t03-wall-empty` vs `.t03-wall-empty`).
    """
    tpl_body = _STYLE_BLOCK_RE.sub(" ", html)
    tpl_body = _INLINE_SCRIPT_BLOCK_RE.sub(" ", tpl_body)
    tpl_body = re.sub(r"<!--[\s\S]*?-->", " ", tpl_body)
    dom_ids = {m.group(1).strip() for m in re.finditer(r'\bid\s*=\s*["\']([^"\']+)["\']', tpl_body, re.I)}
    dom_classes: set[str] = set()
    for cm in re.finditer(r'\bclass\s*=\s*["\']([^"\']+)["\']', tpl_body, re.I):
        for cls in cm.group(1).split():
            if cls:
                dom_classes.add(cls)
    if not dom_ids and not dom_classes:
        return html, 0

    count = 0

    def _swap_tok(prefix: str, name: str) -> str | None:
        if prefix == "#" and name not in dom_ids and name in dom_classes:
            return "."
        if prefix == "." and name not in dom_classes and name in dom_ids:
            return "#"
        return None

    def _fix_script(m):
        nonlocal count
        open_tag, body, close_tag = m.group(1), m.group(2), m.group(3)
        rt_spans = [(rm.start(), rm.end()) for rm in _HF_RUNTIME_BLOCK_RE.finditer(body)]
        in_rt = lambda pos: any(a <= pos < b for a, b in rt_spans)

        def _rep_single(sm):
            nonlocal count
            if in_rt(sm.start()):
                return sm.group(0)
            swapped = _swap_tok(sm.group(3), sm.group(4))
            if not swapped:
                return sm.group(0)
            count += 1
            return f"{sm.group(1)}{sm.group(2)}{swapped}{sm.group(4)}{sm.group(2)}"

        def _rep_array(am):
            nonlocal count
            if in_rt(am.start()):
                return am.group(0)

            def _rep_item(im):
                nonlocal count
                swapped = _swap_tok(im.group(2), im.group(3))
                if not swapped:
                    return im.group(0)
                count += 1
                return f"{im.group(1)}{swapped}{im.group(3)}{im.group(1)}"

            return am.group(1) + _GSAP_QUOTED_SINGLE_TOKEN_RE.sub(_rep_item, am.group(2)) + am.group(3)

        new_body = _GSAP_SINGLE_SEL_RE.sub(_rep_single, body)
        new_body = _GSAP_ARRAY_SEL_RE.sub(_rep_array, new_body)
        return open_tag + new_body + close_tag

    return _INLINE_SCRIPT_BLOCK_RE.sub(_fix_script, html), count


def _strip_container_aria_hidden(html: str) -> tuple[str, int]:
    """Strip `aria-hidden="true"` from non-skeleton, non-`.bg` block content
    containers (`div|section|...`) so `hyperframes check` layout overlap checks
    are never blinded and `aria_hidden_on_content_container` never burns a retry
    (6b0fc5df F8#1). Icon/SVG tags (`svg|path|span|img`) are untouched.
    """
    count = 0

    def _rep(m):
        nonlocal count
        pre, before, _aria, after = m.group(1), m.group(2), m.group(3), m.group(4)
        full_attrs = before + " " + after
        if re.search(r'\bdata-skeleton\s*=\s*["\']stage["\']', full_attrs, re.IGNORECASE):
            return m.group(0)
        cls_m = re.search(r'\bclass\s*=\s*["\']([^"\']*)["\']', full_attrs, re.IGNORECASE)
        if cls_m and "bg" in cls_m.group(1).split():
            return m.group(0)
        count += 1
        return pre + before + after

    return _BLOCK_ARIA_HIDDEN_RE.sub(_rep, html), count


def _lock_stage_card_background(html: str) -> tuple[str, int]:
    """Prevent worker CSS from overriding the skeleton `#stage-card` background
    color (fixes F7 background flash and 2.58:1 contrast drop in 6b0fc5df).

    P0-4 (2026-12-16, Run 2 F3): when stripping a dark background override
    (luminance < 0.25) on a light skeleton `#stage-card`, ALSO strip light
    `color:` / `border-color:` declarations in that same rule block so we never
    leave `#FAF9F5 on #FAF9F5` white-on-white invisible text.
    """
    if not re.search(r'\bid\s*=\s*["\']stage-card["\']', html, re.IGNORECASE):
        return html, 0
    seen_first_bg = False
    first_bg_lum: float | None = None
    count = 0

    def _fix_style(m):
        nonlocal seen_first_bg, first_bg_lum, count
        open_tag, body, close_tag = m.group(1), m.group(2), m.group(3)

        def _rule_rep(rm):
            nonlocal seen_first_bg, first_bg_lum, count
            head, decls, tail = rm.group(1), rm.group(2), rm.group(3)
            bg_m = _BG_DECL_RE.search(decls)
            if not seen_first_bg:
                if bg_m:
                    seen_first_bg = True
                    first_bg_lum = _color_luminance(bg_m.group(0))
                return rm.group(0)
            if not bg_m:
                return rm.group(0)
            override_lum = _color_luminance(bg_m.group(0))
            cleaned = _BG_DECL_RE.sub("", decls)
            if cleaned == decls:
                return rm.group(0)
            # If we stripped a dark background override on a light (or unknown-light)
            # skeleton card, strip paired light foreground/border overrides too.
            skeleton_is_light = first_bg_lum is None or first_bg_lum >= 0.5
            if skeleton_is_light and override_lum is not None and override_lum < 0.25:
                def _strip_light_prop(pm):
                    lum = _color_luminance(pm.group(1))
                    if lum is not None and lum > 0.65:
                        return ""
                    return pm.group(0)

                cleaned = _COLOR_DECL_RE.sub(_strip_light_prop, cleaned)
                cleaned = _BORDER_COLOR_DECL_RE.sub(_strip_light_prop, cleaned)
            count += 1
            return head + cleaned + tail

        return open_tag + _STAGE_CARD_RULE_RE.sub(_rule_rep, body) + close_tag

    return _STYLE_BLOCK_RE.sub(_fix_style, html), count


def _fix_delayed_visible_fromto(html: str) -> tuple[str, int]:
    """Auto-fix delayed non-exit `tl.fromTo(target, { autoAlpha: 0.55 ... }, ...)`
    missing `immediateRender: false` (6b0fc5df F3#1) while ALSO prepending
    `tl.set(target, { autoAlpha: 0 }, 0)` when `target` is not already hidden at
    t=0 so the fix never collides with `fromto_immediate_render_false_unhidden`.
    """
    all_css = "\n".join(m.group(2) for m in _STYLE_BLOCK_RE.finditer(html))
    count = 0

    def _is_hidden_css(sel: str) -> bool:
        toks = re.findall(r"[#.][A-Za-z_-][A-Za-z0-9_-]*", sel)
        tail = toks[-1] if toks else sel.strip()
        if not tail:
            return False
        pat = re.compile(rf"(?:^|[,\s]){re.escape(tail)}(?=[\s,{{:+~>]|$)[^{{]*\{{([^{{}}]+)\}}")
        return any(
            re.search(r"\bopacity\s*:\s*0(?![.\d])|\bvisibility\s*:\s*hidden\b", cm.group(1), re.I)
            for cm in pat.finditer(all_css)
        )

    def _is_hidden_js_zero(body_clean: str, sel: str) -> bool:
        esc = re.escape(sel.strip())
        if re.search(
            rf"\b(?:tl|timeline|gsap)\.set\s*\(\s*[\"'][^\"']*{esc}[^\"']*[\"']\s*,\s*\{{[^{{}}]*\b(?:autoAlpha|opacity)\s*:\s*0(?![.\d])[^{{}}]*\}}\s*(?:,\s*(?:0(?:\.0+)?|['\"](?:0|scene1)['\"]))?\s*\)",
            body_clean,
        ):
            return True
        for am in re.finditer(
            r"\b(?:tl|timeline|gsap)\.set\s*\(\s*\[([^\]]+)\]\s*,\s*\{([^{}]+)\}(?:\s*,\s*([^)]+))?\)",
            body_clean,
        ):
            if not re.search(r"\b(?:autoAlpha|opacity)\s*:\s*0(?![.\d])", am.group(2)):
                continue
            pos_s = (am.group(3) or "0").strip()
            if not _ZERO_POS_RE.match(pos_s):
                continue
            if re.search(rf"[\"']{esc}[\"']", am.group(1)):
                return True
        return False

    def _fix_script(m):
        nonlocal count
        open_tag, body, close_tag = m.group(1), m.group(2), m.group(3)
        # Mask runtime helper block so we never edit __hf internals.
        rt_spans = [(rm.start(), rm.end()) for rm in _HF_RUNTIME_BLOCK_RE.finditer(body)]
        in_rt = lambda pos: any(a <= pos < b for a, b in rt_spans)

        # Parse all top-level fromTo calls in this script
        calls = []
        for fm in _DEGENERATE_FROMTO_RE.finditer(body):
            if in_rt(fm.start()):
                continue
            start_idx = fm.end()
            depth = 1
            in_str: str | None = None
            args: list[tuple[int, int, str]] = []
            arg_start = start_idx
            i = start_idx
            while i < len(body) and depth > 0:
                ch = body[i]
                if in_str:
                    if ch == "\\":
                        i += 2
                        continue
                    if ch == in_str:
                        in_str = None
                    i += 1
                    continue
                if ch in ("'", '"', "`"):
                    in_str = ch
                elif ch in ("(", "{", "["):
                    depth += 1
                elif ch in (")", "}", "]"):
                    depth -= 1
                    if depth == 0:
                        args.append((arg_start, i, body[arg_start:i].strip()))
                        break
                elif ch == "," and depth == 1:
                    args.append((arg_start, i, body[arg_start:i].strip()))
                    arg_start = i + 1
                i += 1
            if depth == 0 and len(args) == 4:
                calls.append((fm, i, args))

        hidden_from = set()
        for _fm, _end, args in calls:
            if re.search(r"\b(?:autoAlpha|opacity)\s*:\s*0(?:\.0+)?(?![.\d])", args[1][2]):
                hidden_from.add(args[0][2].strip())

        label_times = {lm.group(1): float(lm.group(2)) for lm in _ADD_LABEL_RE.finditer(body)}

        def _resolve_pos(raw: str) -> float | None:
            t = raw.strip()
            if re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", t):
                return float(t)
            qm = re.fullmatch(r"['\"]([^'\"]+)['\"]", t)
            if qm and qm.group(1) in label_times:
                return label_times[qm.group(1)]
            return None

        def _has_earlier_tween(sel: str, before_pos: float, call_start: int) -> bool:
            esc = re.escape(sel.strip())
            sel_re = re.compile(rf"['\"][^'\"]*(?:^|[^A-Za-z0-9_-]){esc}(?![A-Za-z0-9_-])[^'\"]*['\"]")
            for cm in _ANY_GSAP_CALL_RE.finditer(body):
                if cm.start() == call_start or in_rt(cm.start()):
                    continue
                d = 1
                s_q: str | None = None
                c_args: list[str] = []
                c_start = cm.end()
                j = cm.end()
                while j < len(body) and d > 0:
                    c = body[j]
                    if s_q:
                        if c == "\\":
                            j += 2
                            continue
                        if c == s_q:
                            s_q = None
                        j += 1
                        continue
                    if c in ("'", '"', "`"):
                        s_q = c
                    elif c in ("(", "{", "["):
                        d += 1
                    elif c in (")", "}", "]"):
                        d -= 1
                        if d == 0:
                            c_args.append(body[c_start:j].strip())
                            break
                    elif c == "," and d == 1:
                        c_args.append(body[c_start:j].strip())
                        c_start = j + 1
                    j += 1
                if d != 0 or len(c_args) < 2:
                    continue
                if not sel_re.search(c_args[0]):
                    continue
                pos_idx = 3 if cm.group(1) == "fromTo" else 2
                if len(c_args) > pos_idx:
                    p_val = _resolve_pos(c_args[pos_idx])
                    if p_val is not None and 0.0 < p_val < before_pos - 1e-6:
                        return True
            return False

        edits: list[tuple[int, int, str]] = []
        need_hide: list[tuple[int, str, str]] = []
        added_hide_sels: set[str] = set()
        for fm, end_i, args in calls:
            t_arg, from_arg, to_arg, pos_arg = (a[2] for a in args)
            if _ZERO_POS_RE.match(pos_arg.strip()):
                continue
            has_imm_false = bool(re.search(r"\bimmediateRender\s*:\s*false\b", to_arg))
            if "immediateRender" in from_arg or "immediateRender" in to_arg:
                # P0-3 (2026-12-16, Run 1 F5 & Run 4 F3): worker explicitly wrote
                # `tl.fromTo(sel, { autoAlpha: 0 }, { ..., immediateRender: false }, pos)`
                # at pos > 0.15s but forgot to hide `sel` in CSS or at t=0.
                pos_val = _resolve_pos(pos_arg)
                from_hidden = bool(re.search(r"\b(?:autoAlpha|opacity)\s*:\s*0(?:\.0+)?(?![.\d])", from_arg))
                if has_imm_false and from_hidden and pos_val is not None and pos_val > 0.15:
                    sm = _SIMPLE_QUOTED_SEL_RE.match(t_arg.strip())
                    if sm:
                        sel = sm.group(2).strip()
                        if (
                            sel not in added_hide_sels
                            and not _is_hidden_css(sel)
                            and not _is_hidden_js_zero(body, sel)
                            and not _has_earlier_tween(sel, pos_val, fm.start())
                        ):
                            added_hide_sels.add(sel)
                            need_hide.append((fm.start(), fm.group(1), t_arg.strip()))
                            count += 1
                continue
            a_m = re.search(r"\b(?:autoAlpha|opacity)\s*:\s*(0?\.[1-9]\d*|1(?:\.0+)?)\b", from_arg)
            if not a_m:
                continue
            from_val = float(a_m.group(1))
            to_hidden = bool(re.search(r"\b(?:autoAlpha|opacity)\s*:\s*0(?:\.0+)?(?![.\d])", to_arg))
            is_clean_exit = (from_val >= 0.99) and to_hidden and (t_arg.strip() not in hidden_from)
            if is_clean_exit:
                continue
            # Inject immediateRender: false into to_arg object literal
            to_s, to_e = args[2][0], args[2][1]
            raw_to = body[to_s:to_e]
            close_brace = raw_to.rfind("}")
            if close_brace < 0:
                continue
            prefix_inner = raw_to[:close_brace].rstrip()
            sep = "" if prefix_inner.endswith(("{", ",")) else ", "
            new_to = prefix_inner + sep + "immediateRender: false " + raw_to[close_brace:]
            edits.append((to_s, to_e, new_to))
            count += 1
            # Co-fix: ensure simple selector is hidden at t=0
            sm = _SIMPLE_QUOTED_SEL_RE.match(t_arg.strip())
            if sm:
                sel = sm.group(2).strip()
                if sel not in added_hide_sels and not _is_hidden_css(sel) and not _is_hidden_js_zero(body, sel):
                    added_hide_sels.add(sel)
                    need_hide.append((fm.start(), fm.group(1), t_arg.strip()))

        if not edits and not need_hide:
            return m.group(0)
        # Apply edits from right to left so offsets stay valid
        new_body = body
        hide_at: dict[int, list[str]] = {}
        for pos, tl_var, t_lit in need_hide:
            hide_at.setdefault(pos, []).append(f"{tl_var}.set({t_lit}, {{ autoAlpha: 0 }}, 0);\n")
        combined = [(s, e, rep) for s, e, rep in edits]
        for pos, stmts in hide_at.items():
            combined.append((pos, pos, "".join(stmts)))
        combined.sort(key=lambda x: (x[0], x[1]), reverse=True)
        for s, e, rep in combined:
            new_body = new_body[:s] + rep + new_body[e:]
        return open_tag + new_body + close_tag

    next_html = _INLINE_SCRIPT_BLOCK_RE.sub(_fix_script, html)
    return next_html, count


def _read_css_prop(style_text: str, prop: str) -> str | None:
    val: str | None = None
    for m in re.finditer(
        rf"(?:^|;)\s*{re.escape(prop)}\s*:\s*([^;]+)", style_text, re.IGNORECASE
    ):
        val = m.group(1).strip()
    return val


def _css_is_zero(val: str | None) -> bool:
    if not val:
        return False
    return bool(re.fullmatch(r"0(?:\.0+)?(?:px|%|vw|vh|cqw|cqh|rem|em)?", val.strip(), re.I))


def _style_has_opaque_bg(style_text: str) -> bool:
    bg = _read_css_prop(style_text, "background-color") or _read_css_prop(style_text, "background")
    if not bg:
        return False
    norm = re.sub(r"\s+", "", bg.lower())
    if norm in ("transparent", "none"):
        return False
    if re.search(r"(?:rgba|hsla)\([^)]*,0(?:\.0+)?\)$", norm):
        return False
    return True


def _style_looks_full_frame_overlay(style_text: str) -> bool:
    pos = (_read_css_prop(style_text, "position") or "").lower()
    if pos not in ("absolute", "fixed"):
        return False
    covers = _css_is_zero(_read_css_prop(style_text, "inset")) or (
        _css_is_zero(_read_css_prop(style_text, "top"))
        and _css_is_zero(_read_css_prop(style_text, "right"))
        and _css_is_zero(_read_css_prop(style_text, "bottom"))
        and _css_is_zero(_read_css_prop(style_text, "left"))
    )
    return covers and _style_has_opaque_bg(style_text)


def _style_has_hidden_initial_state(style_text: str) -> bool:
    op = _read_css_prop(style_text, "opacity")
    if op is not None:
        try:
            if float(op) == 0.0:
                return True
        except ValueError:
            pass
    if (_read_css_prop(style_text, "visibility") or "").lower() == "hidden":
        return True
    if (_read_css_prop(style_text, "display") or "").lower() == "none":
        return True
    return False


def _gsap_vars_hidden(vars_src: str) -> bool:
    if re.search(r"\b(?:opacity|autoAlpha)\s*:\s*0(?:\.0+)?(?![.\d])", vars_src):
        return True
    if re.search(r"\bvisibility\s*:\s*['\"]hidden['\"]", vars_src, re.I):
        return True
    if re.search(r"\bdisplay\s*:\s*['\"]none['\"]", vars_src, re.I):
        return True
    return False


def _gsap_vars_visible(vars_src: str) -> bool:
    if re.search(r"\b(?:opacity|autoAlpha)\s*:\s*(?:0?\.[1-9]\d*|[1-9]\d*(?:\.\d+)?)\b", vars_src):
        return True
    if re.search(r"\bvisibility\s*:\s*['\"](?:visible|inherit)['\"]", vars_src, re.I):
        return True
    disp_m = re.search(r"\bdisplay\s*:\s*['\"]([^'\"]+)['\"]", vars_src, re.I)
    if disp_m and disp_m.group(1).strip().lower() != "none":
        return True
    return False


def _fix_fullscreen_overlay_starts_visible(html: str) -> tuple[str, int]:
    """Deterministically inject CSS `opacity: 0;` on full-frame overlay layers
    animated via GSAP `set`/`to`/`fromTo` that lack an initial hidden state
    (P0-5, 6b249fe8 F5 `.luojia-tilemac`), preventing `@hyperframes/lint`
    `gsap_fullscreen_overlay_starts_visible` from burning verify Round 1.

    Intentionally skips `.from(..., { opacity: 0 })` overlays because adding
    CSS `opacity: 0;` to a `.from()` target would tween 0 -> 0 (invisible);
    those are caught by `frame-selfcheck.mjs` instead.
    """
    style_blocks = list(_STYLE_BLOCK_RE.finditer(html))
    script_blocks = list(_INLINE_SCRIPT_BLOCK_RE.finditer(html))
    if not style_blocks or not script_blocks:
        return html, 0

    style_rules: dict[str, str] = {}
    for sb in style_blocks:
        css_clean = _CSS_COMMENT_OR_CODE_RE.sub(" ", sb.group(2))
        for rm in re.finditer(r"([^{}@]+)\{([^{}]+)\}", css_clean):
            body = rm.group(2)
            for raw_sel in rm.group(1).split(","):
                tok = raw_sel.strip()
                if re.fullmatch(r"[#.][A-Za-z0-9_-]+", tok):
                    style_rules[tok] = f"{style_rules.get(tok, '')};{body}"

    # Collect inline JS (excluding hf-runtime helper & comments)
    js_parts: list[str] = []
    for sb in script_blocks:
        body = _HF_RUNTIME_BLOCK_RE.sub(" ", sb.group(2))
        body = re.sub(r"/\*[\s\S]*?\*/", " ", body)
        body = re.sub(r"(?<!:)//[^\n]*", " ", body)
        js_parts.append(body)
    all_js = "\n".join(js_parts)
    if not all_js.strip():
        return html, 0

    label_times = {lm.group(1): float(lm.group(2)) for lm in _ADD_LABEL_RE.finditer(all_js)}

    def _resolve_pos(raw: str | None) -> float | None:
        if raw is None:
            return None
        t = raw.strip()
        if re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", t):
            return float(t)
        qm = re.fullmatch(r"['\"]([^'\"]+)['\"]", t)
        if qm and qm.group(1) in label_times:
            return label_times[qm.group(1)]
        return None

    # Resolve DOM variable aliases (`const tilemac = document.querySelector(".luojia-tilemac")`)
    var_aliases: dict[str, list[str]] = {}
    for vm in re.finditer(
        r"\b(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*(?:Array\.from\s*\(\s*)?document\.getElementById\s*\(\s*['\"]([^'\"]+)['\"]\s*\)",
        all_js,
    ):
        var_aliases[vm.group(1)] = [f"#{vm.group(2).strip()}"]
    for vm in re.finditer(
        r"\b(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*(?:Array\.from\s*\(\s*|\[\s*\.\.\.)?document\.getElementsByClassName\s*\(\s*['\"]([^'\"]+)['\"]\s*\)",
        all_js,
    ):
        var_aliases[vm.group(1)] = [f".{vm.group(2).strip()}"]
    for vm in re.finditer(
        r"\b(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*(?:Array\.from\s*\(\s*|\[\s*\.\.\.)?document\.querySelector(?:All)?\s*\(\s*['\"]([^'\"]+)['\"]\s*\)",
        all_js,
    ):
        var_aliases[vm.group(1)] = re.findall(r"[#.][A-Za-z0-9_-]+", vm.group(2))
    for vm in re.finditer(
        r"\b(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*['\"]([#.][^'\"]+)['\"]",
        all_js,
    ):
        var_aliases.setdefault(vm.group(1), re.findall(r"[#.][A-Za-z0-9_-]+", vm.group(2)))

    def _expand_tokens(expr: str) -> set[str]:
        s = expr.strip()
        toks: set[str] = set()
        if not s:
            return toks
        qm = re.fullmatch(r"(['\"`])([\s\S]+)\1", s)
        if qm:
            toks.update(re.findall(r"[#.][A-Za-z0-9_-]+", qm.group(2)))
            return toks
        if s.startswith("[") and s.endswith("]"):
            for part in s[1:-1].split(","):
                toks.update(_expand_tokens(part))
            return toks
        if re.fullmatch(r"[A-Za-z_$][\w$]*", s) and s in var_aliases:
            toks.update(var_aliases[s])
        return toks

    # Parse GSAP visibility events
    vis_events: list[dict] = []
    call_re = re.compile(r"\b(tl|timeline|gsap)\.(set|to|from|fromTo)\s*\(")
    for cm in call_re.finditer(all_js):
        callee, method = cm.group(1), cm.group(2)
        depth = 1
        in_str: str | None = None
        args: list[str] = []
        arg_start = cm.end()
        i = cm.end()
        while i < len(all_js) and depth > 0:
            ch = all_js[i]
            if in_str:
                if ch == "\\":
                    i += 2
                    continue
                if ch == in_str:
                    in_str = None
                i += 1
                continue
            if ch in ("'", '"', "`"):
                in_str = ch
            elif ch in ("(", "{", "["):
                depth += 1
            elif ch in (")", "}", "]"):
                depth -= 1
                if depth == 0:
                    args.append(all_js[arg_start:i].strip())
                    break
            elif ch == "," and depth == 1:
                args.append(all_js[arg_start:i].strip())
                arg_start = i + 1
            i += 1
        if depth != 0 or len(args) < 2:
            continue
        toks = _expand_tokens(args[0])
        if not toks:
            continue
        if method == "fromTo":
            if len(args) < 3:
                continue
            from_v, to_v = args[1], args[2]
            pos = _resolve_pos(args[3]) if len(args) >= 4 else 0.0
            if pos is None:
                pos = 0.0
            imm_false = bool(re.search(r"\bimmediateRender\s*:\s*false\b", to_v))
            if _gsap_vars_hidden(from_v) and not imm_false:
                vis_events.append({
                    "tokens": toks, "method": "set", "pos": 0.0,
                    "hidden": True, "visible": False,
                })
            if _gsap_vars_visible(to_v) or _gsap_vars_hidden(to_v):
                vis_events.append({
                    "tokens": toks, "method": method, "pos": pos,
                    "hidden": _gsap_vars_hidden(to_v),
                    "visible": _gsap_vars_visible(to_v),
                })
        else:
            vars_v = args[1]
            pos = 0.0 if callee == "gsap" else (_resolve_pos(args[2]) if len(args) >= 3 else 0.0)
            if pos is None:
                pos = 0.0
            hid = _gsap_vars_hidden(vars_v)
            vis = (method == "from" and hid) or (method != "from" and _gsap_vars_visible(vars_v))
            if hid or vis:
                vis_events.append({
                    "tokens": toks, "method": method, "pos": pos,
                    "hidden": hid and method != "from",
                    "visible": vis,
                })

    if not vis_events:
        return html, 0

    tpl_body = _STYLE_BLOCK_RE.sub(" ", html)
    tpl_body = _INLINE_SCRIPT_BLOCK_RE.sub(" ", tpl_body)
    tpl_body = re.sub(r"<!--[\s\S]*?-->", " ", tpl_body)

    selectors_to_hide: list[str] = []
    seen_targets: set[str] = set()
    for tm in re.finditer(r"<([a-zA-Z][a-zA-Z0-9-]*)\b([^>]*)>", tpl_body):
        attrs = tm.group(2)
        id_m = re.search(r'\bid\s*=\s*["\']([^"\']+)["\']', attrs, re.I)
        cls_m = re.search(r'\bclass\s*=\s*["\']([^"\']+)["\']', attrs, re.I)
        inline_m = re.search(r'\bstyle\s*=\s*["\']([^"\']*)["\']', attrs, re.I)
        sels: list[str] = []
        if id_m:
            id_val = id_m.group(1).strip()
            if id_val == "root":
                continue
            sels.append(f"#{id_val}")
        if cls_m:
            for c in cls_m.group(1).split():
                if c:
                    sels.append(f".{c}")
        if not sels:
            continue
        combined_style = ";".join(
            [inline_m.group(1) if inline_m else ""]
            + [style_rules[s] for s in sels if s in style_rules]
        )
        if not _style_looks_full_frame_overlay(combined_style):
            continue
        if _style_has_hidden_initial_state(combined_style):
            continue
        matched_events = sorted(
            [ev for ev in vis_events if any(s in ev["tokens"] for s in sels)],
            key=lambda ev: ev["pos"],
        )
        if not matched_events:
            continue
        if any(ev["pos"] <= 0.05 and ev["hidden"] for ev in matched_events):
            continue
        first_visible = next((ev for ev in matched_events if ev["visible"]), None)
        if first_visible is None:
            continue
        # Never auto-inject CSS opacity: 0 on a `.from()` target (would tween 0 -> 0).
        if first_visible["method"] == "from":
            continue
        later_hidden = any(
            ev["pos"] >= first_visible["pos"] and ev["hidden"] for ev in matched_events
        )
        if not later_hidden and first_visible["pos"] <= 0.05:
            continue
        # Choose a selector that has a simple CSS rule in <style>
        target_sel = next(
            (s for s in sels if s in first_visible["tokens"] and s in style_rules),
            next((s for s in sels if s in style_rules), None),
        )
        if target_sel and target_sel not in seen_targets:
            seen_targets.add(target_sel)
            selectors_to_hide.append(target_sel)

    if not selectors_to_hide:
        return html, 0

    count = 0
    hide_set = set(selectors_to_hide)

    def _fix_style(m):
        nonlocal count
        open_tag, body, close_tag = m.group(1), m.group(2), m.group(3)

        def _rule_rep(rm):
            nonlocal count
            sel_head, decls = rm.group(1), rm.group(2)
            sel_tok = sel_head.strip()
            if sel_tok not in hide_set:
                return rm.group(0)
            if _style_has_hidden_initial_state(decls):
                return rm.group(0)
            hide_set.discard(sel_tok)
            count += 1
            if "\n" in decls:
                indent_m = re.search(r"\n([ \t]+)\S", decls)
                indent = indent_m.group(1) if indent_m else "    "
                return f"{sel_head}{{\n{indent}opacity: 0;{decls}}}"
            return f"{sel_head}{{ opacity: 0; {decls.strip()} }}"

        next_body = re.sub(
            r"([#.][A-Za-z0-9_-]+[ \t]*)\{([^{}]+)\}", _rule_rep, body
        )
        return open_tag + next_body + close_tag

    return _STYLE_BLOCK_RE.sub(_fix_style, html), count


_HEADING_TAG_RE = re.compile(r"(<h[12]\b[^>]*>)([\s\S]*?)(</h[12]>)", re.I)
_TRAILING_HEADING_COMMA_RE = re.compile(
    r"(\S)\s*[,，](\s*(?:</(?:span|em|strong|i|b|u|mark|small)>\s*)*)$",
    re.I,
)


def _strip_dangling_heading_commas(html: str) -> tuple[str, int]:
    """Strip stray trailing commas on standalone `<h1>`/`<h2>` headings.

    Visual Phase B prose occasionally puts an American-English clause comma
    inside quotes (e.g. `headline "Fields at the top," its final word...`),
    which frame_html copies verbatim into `<h1>Fields at the top,</h1>`.
    """
    count = 0

    def _fix_heading(m: re.Match) -> str:
        nonlocal count
        open_tag, inner, close_tag = m.group(1), m.group(2), m.group(3)
        new_inner, n = _TRAILING_HEADING_COMMA_RE.subn(r"\1\2", inner, count=1)
        if n:
            count += 1
            return open_tag + new_inner + close_tag
        return m.group(0)

    return _HEADING_TAG_RE.sub(_fix_heading, html), count


def _normalize_frame_html(html: str) -> tuple[str, list[str]]:
    """Deterministic pre-selfcheck cleanup for mechanical hedge/worker typos."""
    notes: list[str] = []
    out, n_digit = _rewrite_digit_led_selectors(html)
    if n_digit:
        notes.append(f"digit-led-selectors={n_digit}")
    out, n_scale = _strip_redundant_css_scale_transforms(out)
    if n_scale:
        notes.append(f"css-scale-strip={n_scale}")
    out, n_fromto = _rewrite_degenerate_delayed_fromto(out)
    if n_fromto:
        notes.append(f"degenerate-fromto-to-set={n_fromto}")
    out, n_aria = _strip_container_aria_hidden(out)
    if n_aria:
        notes.append(f"container-aria-hidden-strip={n_aria}")
    out, n_swapped = _fix_swapped_id_class_selectors(out)
    if n_swapped:
        notes.append(f"swapped-id-class={n_swapped}")
    out, n_delayed = _fix_delayed_visible_fromto(out)
    if n_delayed:
        notes.append(f"delayed-fromto-imm-false={n_delayed}")
    out, n_cardbg = _lock_stage_card_background(out)
    if n_cardbg:
        notes.append(f"stage-card-bg-lock={n_cardbg}")
    out, n_overlay = _fix_fullscreen_overlay_starts_visible(out)
    if n_overlay:
        notes.append(f"fullscreen-overlay-initial-hide={n_overlay}")
    out, n_comma = _strip_dangling_heading_commas(out)
    if n_comma:
        notes.append(f"heading-trailing-comma-strip={n_comma}")
    return out, notes


def _normalize_frame_file(frame_path: str) -> list[str]:
    if not os.path.isfile(frame_path):
        return []
    try:
        with open(frame_path, encoding="utf-8") as f:
            raw = f.read()
    except OSError:
        return []
    cleaned, notes = _normalize_frame_html(raw)
    if notes and cleaned != raw:
        with open(frame_path, "w", encoding="utf-8") as f:
            f.write(cleaned)
    return notes


def _extract_and_write_frame_html(frame_path: str, text: str | None) -> bool:
    """Write extracted `<template>…</template>` to ``frame_path``; True on success."""
    html = _extract_template_html(text)
    if not html:
        return False
    html, _notes = _normalize_frame_html(html)
    os.makedirs(os.path.dirname(frame_path), exist_ok=True)
    with open(frame_path, "w", encoding="utf-8") as f:
        f.write(html + "\n")
    return True


def _worker_prompt(
    frame_id,
    skeleton_mode,
    project_dir=None,
    dispatch_text=None,
    text_out=False,
    workdir=None,
):
    """Build the per-frame worker prompt with dispatch inlined.

    P0-2 (2026-11-25): all frame-agnostic instructions come FIRST, followed by
    `## Dispatch` (whose shared prefix — Project inputs / Role card / frame.md
    excerpt / video-wide Design contract — is identical across all frames), and
    ONLY THEN the frame-specific target path, reply protocol, and (in text-out
    mode) inlined skeleton. This lets concurrent frame workers hit prompt prefix
    cache across frames.
    """
    if dispatch_text is None:
        if not project_dir:
            raise ValueError(
                "_worker_prompt requires project_dir or dispatch_text")
        dispatch_text = _load_dispatch_text(project_dir, frame_id)
    frame_file = f"compositions/frames/{frame_id}.html"
    sk_dir = workdir or project_dir
    is_rich = bool(skeleton_mode and sk_dir and _is_rich_skeleton(sk_dir, frame_id))
    recipes_mode = _recipes_mode(dispatch_text)
    if text_out:
        fill_line = (
            "Your job is to FILL the pre-built skeleton inlined at the end of "
            "this prompt, not design from scratch: output the COMPLETE filled "
            "`<template>…</template>` directly as your FINAL message text in ONE "
            "turn (no Write/Edit/Bash tools, no prose summary, checklist, or "
            "explanation before/after the `<template>`). The driver extracts "
            "`<template>…</template>`, writes your target frame file, runs "
            f"`node {FRAME_SELFCHECK_SCRIPT}`, and re-dispatches (bounded) with "
            "FAIL findings if needed. On an unrecoverable failure instead reply "
            "only: `fail <frame_id>: <reason>`."
            if skeleton_mode else
            "Output the COMPLETE `<template>…</template>` directly as your FINAL "
            "message text in ONE turn (no Write/Edit/Bash tools, no prose "
            "summary, checklist, or explanation). The driver extracts it, writes "
            "your target frame file, and runs frame-selfcheck."
        )
    else:
        fill_line = (
            f"A pre-built skeleton already exists at your target frame file (a "
            f"`{SKELETON_MARK}` comment marks it). Your job is to FILL it, not "
            "design from scratch: after reading the skeleton, write the complete "
            "file in ONE Write (or one large Edit) when it will be under ~15 KB "
            "— do not split style → body → script into separate edits. Only a "
            "larger file is chunked; any single Write input must stay under "
            "~20 KB (InputValidationError). You may add/remove any node or "
            "rewrite the file wholly (last write wins). Do NOT write a new "
            "minimal skeleton first — it is already there."
            if skeleton_mode else
            "You must create your target frame file: write it in ONE Write when "
            "it will be under ~15 KB; only a larger file is chunked, and any "
            "single Write input must stay under ~20 KB (InputValidationError)."
        )
    if recipes_mode == "full":
        recipe_line = (
            "What the dispatch inlines: the frame.md design-token excerpt, the rule "
            "card, your storyboard block, and every "
            "cited rule recipe IN FULL under `## Rule recipes (full)`. Do "
            "NOT Read any recipe; never open frame.md or _role.md — they cannot "
            "add what the dispatch already carries.")
    elif recipes_mode == "snippets":
        if text_out:
            recipe_line = (
                "What the dispatch inlines: the frame.md design-token excerpt, the rule "
                "card, your storyboard block, and a "
                "mechanism + core-code SNIPPET of every cited recipe under "
                "`## Rule recipes (snippets)`. Everything you need is inlined — do "
                "NOT Read any recipe, frame.md, or _role.md.")
        else:
            recipe_line = (
                "What the dispatch inlines: the frame.md design-token excerpt, the rule "
                "card, your storyboard block, and a "
                "mechanism + core-code SNIPPET of every cited recipe under "
                "`## Rule recipes (snippets)`. Do NOT batch-read recipe files — Read a full "
                "recipe only when a detail you need is missing from its snippet (at "
                "most once per recipe); never open frame.md or _role.md — they cannot "
                "add what the dispatch already carries.")
    else:
        recipe_line = (
            "What the dispatch inlines: the frame.md design-token excerpt, the rule "
            "card, and your storyboard block. Rule "
            "recipes are NOT inlined — the dispatch carries only a `## Rule index` "
            "of `RULES_DIR/<id>.md` paths. In your FIRST tool turn, Read every "
            "recipe listed in the Rule index in one parallel batch (all Read calls "
            "in that same turn), then do not re-read them; never open frame.md or "
            "_role.md — they cannot add what the dispatch already carries.")
    mode_gate_line = (
        "Do NOT run frame-selfcheck and do NOT use Bash, Write, or Edit — the "
        "driver writes the file from your `<template>…</template>` output and "
        "runs frame-selfcheck."
        if text_out else
        f"Do NOT run frame-selfcheck and do NOT use Bash — the driver runs "
        f"`node {FRAME_SELFCHECK_SCRIPT}` on your target frame file after you "
        "finish and will re-dispatch you (bounded) with FAIL findings if needed. "
        "No summary, checklist, or explanation — any extra text is wasted wall time."
    )
    turn_line = (
        "Never edit STORYBOARD.md. Turn discipline: emit the complete "
        "`<template>…</template>` immediately in your FIRST turn — there is "
        "nothing to deliberate or re-read because the dispatch and skeleton "
        "BELOW already carry your complete spec. You are TRANSCRIBING that spec "
        "into HTML, not redesigning it."
        if text_out else
        "Never edit STORYBOARD.md. Turn discipline: your Write (or first Edit) "
        "is your FIRST action after reading the skeleton and any recipe batch "
        "read — there is nothing to reason about between Read and Write, because "
        "the dispatch BELOW already carries your complete spec. You are "
        "TRANSCRIBING that spec into HTML, not redesigning it."
    )
    draft_line = (
        "Keep thinking to a few lines of transcription notes. Never draft full "
        "CSS/HTML/JS inside thinking — write the code once directly in your "
        "visible `<template>…</template>` output."
        if text_out else
        "Keep thinking to a few lines of transcription notes. Draft CSS/HTML/JS "
        "only inside Write/Edit arguments, never in thinking. Every turn ends "
        "with a tool call or visible text."
    )
    cut_line = (
        "" if text_out else
        f" Optional, at most once: {CUT_CATALOG_PATH} (only for within-scene cut seams)."
    )
    skeleton_html = _read_skeleton_text(sk_dir, frame_id) if skeleton_mode else ""
    has_stage_card = 'id="stage-card"' in skeleton_html
    has_hf_runtime = "const __hf =" in skeleton_html
    if is_rich:
        rich_note = (
            "\n- Rich skeleton: the skeleton already carries a full-duration ground "
            "clip (`data-skeleton=\"bg\"`, track 0) and Scene labels (`scene1`, "
            "`scene2`, …) on the registered `tl` — style and reuse them, and drop "
            "`data-skeleton` from the ground clip once it is styled."
        )
        if has_stage_card:
            rich_note += (
                "\n- Shared-stage scaffold: the pinned `.hf-stage-lockup` and "
                "`#stage-card` are ALREADY built with collision-free cross-frame CSS "
                "— KEEP `.hf-stage-*` styles, DOM, and `data-skeleton=\"stage\"` intact "
                "(`.hf-stage-lockup` and its `[data-slot-index]` states are READ-ONLY "
                "per frame — NEVER move, resize, re-label, or target `.hf-stage-*` / "
                "`[data-slot-index]` in `<script>`), drop "
                "`data-skeleton` from `#stage-card`, and author this frame's hero "
                "content INSIDE `#stage-card`. When the storyboard prose describes "
                "a different card width, column count, single-card layout, or "
                "lockup title/slot DOM rewrite, the SCAFFOLD GEOMETRY WINS — do not "
                "reconcile or redesign it; map the prose's content onto `#stage-card`. "
                "Do NOT duplicate the `.hf-stage-lockup` slot pills as another identical "
                "row inside `#stage-card`, and NEVER fade `#stage-card` to `autoAlpha: 0` "
                "in the closing Scene (keep `#stage-card` visible with a summary/lockup)."
            )
        if has_hf_runtime:
            rich_note += (
                "\n- Pre-injected `__hf` helpers: prefer `__hf.type(tl, textEl, "
                "caretEl, fullStr, startAt, dur)` for deterministic character typing "
                "(guarantees the full string lands with zero missing tail chars) and "
                "`__hf.draw(tl, svgPathElOrSel, startAt, dur, ease)` for SVG stroke draw-on."
            )
    else:
        rich_note = ""
    if text_out:
        skeleton_sec = (
            f"\n\n## Pre-built skeleton (fill and output the complete `<template>…</template>`)\n\n"
            f"```html\n{skeleton_html}\n```"
            if skeleton_html else ""
        )
        target_block = (
            f"## Target frame & output protocol\n\n"
            f"- Frame id: `{frame_id}`\n"
            f"- Text-out override: tools are disabled in this session — ignore any "
            f"rule-card note about `Read`, `Write`, or replying `done OK`; emit "
            f"ONLY the filled `<template>…</template>` directly.\n"
            f"- Scope is exactly one file: {frame_file} (driver writes it from "
            f"your `<template>…</template>` output; do NOT Read "
            f"`.hyperframes/frame-packets/{frame_id}.dispatch.md`).{rich_note}\n"
            f"- Thinking discipline: cap planning at <=12 short bullets (element roles + "
            f"scene timestamps ONLY, <=400 words total) — NEVER convert `cqw`/`cqh` to "
            f"pixels (`1cqw = 10.8px`) or compute character-width pixel arithmetic "
            f"(`19 chars * 0.44 * 72`) in thinking (rely on flex/grid + `max-width: 100%`); "
            f"NEVER draft raw CSS rules, HTML markup, SVG `<path d=\"…\">` / `viewBox` "
            f"coordinate math, or GSAP `tl.*` code blocks inside thinking; NEVER run a "
            f"mental `Potential selfcheck:` / `Potential issue:` audit loop or line-by-line "
            f"CSS/JS review in thinking — write the code ONCE directly inside "
            f"`<template>…</template>` right after the <=12 bullets; the Python driver "
            f"runs `frame-selfcheck.mjs` automatically in 0.1s. Use static CSS grid/flex "
            f"(no `xPercent` track-panning math) and simple round SVG viewBox coords "
            f"(`0 0 100 100` or `0 0 400 160`) directly on the first pass.\n"
            f"- Reply ONLY with the complete `<template>…</template>` fragment "
            f"(no markdown commentary; on unrecoverable failure reply only: "
            f"`fail {frame_id}: <reason>`).{skeleton_sec}"
        )
    else:
        target_block = (
            f"## Target frame & output protocol\n\n"
            f"- Frame id: `{frame_id}`\n"
            f"- Scope is exactly one file: {frame_file} (do NOT Read "
            f"`.hyperframes/frame-packets/{frame_id}.dispatch.md`).{rich_note}\n"
            f"- When you have written the fill, your final reply is ONLY this "
            f"one line: done OK {frame_id}\n"
            f"- On an unrecoverable failure instead reply only: fail {frame_id}: <reason>"
        )
    if text_out:
        dispatch_text = dispatch_text.replace(
            "Do NOT batch-read the recipes; Read a full `RULES_DIR/<id>.md` only when a detail you need is missing (at most once per recipe). This overrides the card's first-turn recipe batch read.",
            "Implement directly from these mechanism + core-code snippets (tools are disabled in this session — do NOT call Read).",
        ).replace(
            "// … truncated — Read the full recipe for the rest",
            "// … snippet end (implement from the mechanism + core pattern above)",
        )
    has_ledger = "## Layout ledger" in dispatch_text or "## Motion ledger" in dispatch_text
    ledger_line = (
        "- when the dispatch carries a `## Layout ledger` / `## Motion ledger`,\n"
        "  transcribe their concrete values verbatim (place/size/color/ease/dur) — they\n"
        "  ARE the layout decisions; do not re-derive them.\n"
        if has_ledger else ""
    )
    return f"""You are one per-frame HTML worker for a HyperFrames video.

The complete merged dispatch for your frame is INLINED below — treat it as the
authoritative contract. Do NOT Read `.dispatch.md` or any other packet/dispatch
file; re-reading only wastes turns. {fill_line}

Never read, open, or write any other file under compositions/frames/ (sibling
workers own those frames), any other frame's .dispatch.md / packet, or
STORYBOARD.md — exploring sibling frames burns turns and cannot help this frame.

{mode_gate_line}

{recipe_line}{cut_line}

Conflict priority (higher wins): the `## Resolved conflicts` rulings at the end
of the dispatch (when present — they already settle the contradictions, do not
re-deliberate) > the time-coded Scene list in your storyboard block >
`## Video direction` / design contract > frame.md narrative prose. frame.md
token VALUES (hex, font families) are always exact.

{turn_line} Hard no-ops in thinking (each wastes the whole turn):
- do NOT re-list the Scene beats — they are in your storyboard block below;
- do NOT recompute cqw/cqh pixel equivalents or re-verify positions — place
  elements straight off the roles/`focal`/Scene text on the composition's
  cqw·cqh grid; write cqw/cqh values, not pixel math;
- do NOT re-decide colors, type sizes, or layout — frame.md tokens and the
  `## Video direction` block already fix them; name elements after their roles;
- NEVER run a mental `Potential selfcheck:` / `Potential issue:` audit loop or
  line-by-line CSS/JS review in thinking — the driver runs `frame-selfcheck.mjs`
  automatically in 0.1s.
{ledger_line}- layout & visual guardrails: NEVER add an in-frame `.caption-band` or bottom
  subtitle bar (`captions.html` owns `y > 83cqh`); use `display: flex` or
  `display: grid` (`padding`, `gap`, `box-sizing: border-box`) inside cards and
  side-by-side panels instead of raw `position: absolute` row/column offsets;
  when placing a connector `<svg viewBox="…">` inside a `display: flex` row,
  ALWAYS set `flex: 1 1 0; width: 0; min-width: 0;` (NEVER `flex: 1 1 auto`,
  which expands to the SVG's intrinsic aspect-ratio width and overflows the row);
  keep text on white/cream surfaces in dark `ink` (ALL candies — coral `#E85D4E`,
  yellow, lime, mint, peach, lavender, sky, violet — are for pill/badge/bar FILLS
  only, NEVER CSS text `color:` on white/cream); inline highlight pills around
  serif words MUST include vertical padding (e.g. `padding: 0.08em 0.45em;
  line-height: 1.15`) so ascenders never touch the 2px border;
  NEVER set `white-space: nowrap` on multi-word sentences or
  headlines (>4 words — only short pill/badge labels may use `nowrap`), and keep
  sentence containers within `max-width: 84cqw` with wrapping enabled so text
  never clips off-canvas; when replacing or shrinking an element A into a new
  badge/pill element B, set `autoAlpha: 0` on A at the exact handoff so A and B
  never ghost side-by-side; NEVER place a wide (`>70cqw`) absolute-positioned
  `<svg preserveAspectRatio="none">` bracket/frame directly on `#root` around a
  narrower centered group (place brackets inside the tight flex/grid group
  container or use CSS `border`).
- NO manual `gsap.ticker` / `requestAnimationFrame` loops or full-frame
  `onUpdate` master state machines to drive scene transitions or typing — use
  `tl.set` (instant text swaps), `__hf.type` (character typing), `tl.to` /
  `tl.fromTo`, and `__hf.draw`; bounded per-effect `onUpdate` proxies from an
  inlined recipe (e.g. `chromatic-glitch` amplitude envelope or
  `sine-wave-loop` phase) are allowed.
- NO inline `<svg><feTurbulence>` noise filters or URL-encoded SVG data-URI
  grain textures — use flat colors and lightweight CSS `radial-gradient` only.
{draft_line}

## Dispatch (authoritative — already complete)

{dispatch_text.rstrip()}

{target_block}
"""


def _worker_done_ok(frame_id: str, text: str | None) -> bool:
    """True when the worker result contains ``done OK <frame_id>``.

    Frame ids may end with a non-word character (e.g. ``01-`` when the title
    slug collapsed). A trailing ``\\b`` then fails at EOL, so we require the id
    followed by end-of-string or whitespace instead.
    """
    if not text:
        return False
    return bool(
        re.search(rf"\bdone\s+OK\s+{re.escape(frame_id)}(?!\S)", text, re.I)
    )


def _run_frame_selfcheck(project_dir: str, frame_id: str) -> tuple[bool, str]:
    """Run ``frame-selfcheck.mjs`` on one frame. Returns ``(pass, output)``."""
    frame_rel = f"compositions/frames/{frame_id}.html"
    frame_abs = os.path.join(project_dir, frame_rel)
    if not os.path.isfile(frame_abs):
        return False, f"[FAIL] file not found: {frame_rel}"
    proc = subprocess.run(
        ["node", FRAME_SELFCHECK_SCRIPT, frame_abs],
        capture_output=True,
        text=True,
        cwd=project_dir,
    )
    out = ((proc.stdout or "") + (proc.stderr or "")).strip()
    if not out:
        out = f"(frame-selfcheck exit {proc.returncode})"
    return proc.returncode == 0, out


def _failure_note(
    frame_id: str,
    rc: int,
    text: str | None,
    sc_ok: bool,
    selfcheck_out: str = "",
    text_out: bool = False,
) -> str:
    parts: list[str] = []
    if rc == 124:
        parts.append("prior attempt hit its wall-clock timeout")
    elif rc == TRUNCATED_RC:
        parts.append(
            "prior attempt was killed: a turn hit the output cap with thinking "
            "only (hard truncation, nothing visible). This retry has a larger "
            "output cap — still write early and keep each turn's thinking short")
    elif rc != 0:
        parts.append(f"prior attempt exited non-zero (rc={rc})")
    elif text_out and _extract_template_html(text) is None:
        tail = (text or "").strip()[-300:]
        parts.append(
            "prior attempt finished without a complete <template>…</template> block "
            f"(possibly truncated); last words: {tail or '∅'}"
        )
    elif not text_out and not _worker_done_ok(frame_id, text):
        tail = (text or "").strip()[-300:]
        parts.append(
            "prior attempt finished without done OK "
            f"(possibly truncated); last words: {tail or '∅'}"
        )
    if not sc_ok and selfcheck_out:
        parts.append("frame-selfcheck findings:\n" + selfcheck_out[-2000:])
    return " | ".join(parts) if parts else "prior attempt failed gate"


_STORYBOARD_LOCK = threading.Lock()


def _mark_animated_storyboard(project_dir, frame_id):
    with _STORYBOARD_LOCK:
        return _mark_animated_storyboard_locked(project_dir, frame_id)


def _mark_animated_storyboard_locked(project_dir, frame_id):
    path = os.path.join(project_dir, STORYBOARD_FILENAME)
    with open(path, "r", encoding="utf-8") as f:
        text = f.read()
    block_re = re.compile(
        r"^## (?:Frame|Beat|Scene)\b[^\n]*$(.*?)(?=^## (?:Frame|Beat|Scene)\b|^## Video direction|\Z)",
        re.M | re.S)
    needle = re.compile(rf"^- src:\s*.*{re.escape(frame_id)}\.html", re.M)
    for m in block_re.finditer(text):
        block = m.group(1)
        if not needle.search(block):
            continue
        new_block, n = re.subn(r"^- status:\s*\w+", "- status: animated",
                               block, count=1, flags=re.M)
        if n:
            with open(path, "w", encoding="utf-8") as f:
                f.write(text[:m.start(1)] + new_block + text[m.end(1):])
            return True
        _LOGGER.warning("status bullet not found/updated for frame id=%s", frame_id)
    return False


def _preflight_dispatch(project_dir, frame_ids, skeleton_mode):
    pkt = os.path.join(project_dir, FRAME_PACKETS_DIR)
    for fid in frame_ids:
        if not os.path.isfile(os.path.join(pkt, f"{fid}{DISPATCH_SUFFIX}")):
            raise RuntimeError(
                f"missing dispatch doc for {fid} — re-run frame-packets with "
                "HTMLVIDEO_FRAME_PACKETS_DISPATCH_VER >= 2")
    if skeleton_mode:
        for fid in frame_ids:
            p = os.path.join(project_dir, "compositions", "frames", f"{fid}.html")
            if not os.path.isfile(p):
                raise RuntimeError(
                    f"skeleton missing for {fid} while HTMLVIDEO_FRAME_HTML_SKELETON "
                    "is on — re-run frame-packets or set HTMLVIDEO_FRAME_HTML_SKELETON=0")
            with open(p, encoding="utf-8") as f:
                if SKELETON_MARK not in f.read():
                    raise RuntimeError(
                        f"frame file for {fid} is not a pre-built skeleton while "
                        "HTMLVIDEO_FRAME_HTML_SKELETON is on")


def _repair_prompt(assemble_msg):
    return (f"You are repairing a HyperFrames assembled project. The assemble-index "
            f"step failed with:\n{(assemble_msg or '')[-2000:]}\n"
            f"Make the CHEAPEST safe structural edit to compositions/frames/*.html that "
            f"fixes the reported problem (do not touch STORYBOARD.md). Stop after the "
            f"edit — the pipeline re-runs assemble itself.")


def _assemble_index(project_dir, logger):
    log = logger.info if logger else (lambda *a, **k: None)
    max_repair = _env_positive_int(
        "HTMLVIDEO_FRAME_HTML_REPAIR_ROUNDS", DEFAULT_REPAIR_ROUNDS,
        logger or logging.getLogger("frame-html"))
    ret, msg = 1, ""
    for round_no in range(1 + max_repair):
        ret, msg = build_index_html(logger, project_dir)
        if ret == 0:
            return
        if "script_path" in (msg or ""):
            # a script-path error is not repairable by editing frames
            raise RuntimeError(f"assemble failed: {msg}")
        if round_no < max_repair:
            log("assemble FAILED, repair round %d/%d", round_no + 1, max_repair)
            run_claude(project_dir, _repair_prompt(msg), logger, skill="repair")
    raise RuntimeError(f"assemble failed after {max_repair} repair round(s): {msg}")


def _frame_path(project_dir, frame_id):
    return os.path.join(project_dir, "compositions", "frames", f"{frame_id}.html")


def _file_hash(path):
    try:
        with open(path, "rb") as f:
            return hashlib.sha256(f.read()).hexdigest()
    except OSError:
        return None


def _redispatch_suffix(note, text_out=False):
    if text_out:
        return (
            f"\n[RE-DISPATCH] {note}\n"
            "Fix every finding above and output the COMPLETE corrected "
            "`<template>…</template>` directly in ONE turn (no tools, no "
            "single-turn thinking marathon). Do NOT run selfcheck yourself — "
            "the driver writes the file and re-checks."
        )
    return (
        f"\n[RE-DISPATCH] {note}\n"
        "The frame file may already hold a skeleton or your own "
        "partial content — fix the findings above; first edit by your second "
        "turn; no single-turn marathon. Do NOT run selfcheck "
        "yourself — the driver will re-check after you reply."
    )


def _salvage_prompt(frame_id, project_dir, reason):
    frame_file = f"compositions/frames/{frame_id}.html"
    try:
        with open(_frame_path(project_dir, frame_id), encoding="utf-8") as f:
            current = f.read()
    except OSError:
        current = "(unreadable)"
    dispatch_text = _load_dispatch_text(project_dir, frame_id)
    return f"""You are finishing ONE HyperFrames frame: {frame_file}.
The previous worker session for this frame was cut off ({reason}) after it had
already written substantial work; the file passes the frame-selfcheck structure
gates (at most the timeline is still unfilled). This is a short FINISH pass,
not a rebuild:

- Compare the current file (inlined below) against the dispatch (inlined
  below). Complete only what is missing or obviously unfinished (Scenes with
  no timeline phase, placeholder comments, empty containers). Keep everything
  that already works; do not redesign or rewrite from scratch.
- Do NOT Read anything — no recipe, packet, dispatch, frame.md or sibling
  frame; everything you need is inlined. Edit only {frame_file}.
- Do NOT run frame-selfcheck and do NOT use Bash; the driver re-checks.
- Use a few small Edits at most, keep thinking short, then reply exactly:
  done OK {frame_id}
  If the file already covers every Scene, reply done OK {frame_id} at once.
  If it cannot be finished: fail {frame_id}: <reason>

## Current file ({frame_file})

```html
{current.rstrip()}
```

## Dispatch (authoritative)

{dispatch_text.rstrip()}
"""


def _salvageable(sc_ok: bool, sc_out: str) -> bool:
    """Selfcheck PASS, or the only FAIL is skeleton_unfilled with real #root
    content (body written, timeline not yet) — worth a finish pass."""
    if sc_ok:
        return True
    fails = [ln for ln in (sc_out or "").splitlines() if ln.startswith("[FAIL]")]
    return bool(fails) and all(
        "(skeleton_unfilled)" in ln and "root-empty" not in ln for ln in fails)


def _phase_a_suffix(frame_id):
    return (
        f"\n[TWO-PHASE — PHASE A of 2] This session writes ONLY the `<style>` "
        f"block and the `#root` body markup of compositions/frames/{frame_id}.html "
        "(every Scene's elements in their rest layout, clips with timing attrs). "
        "Do NOT write timeline tweens and do NOT read rule recipes — leave the "
        "script block as the skeleton has it; Phase B adds the motion in a "
        f"separate session. When style + body are written, reply exactly: "
        f"phase-a OK {frame_id}\n"
    )


def _phase_b_suffix(frame_id, project_dir):
    try:
        with open(_frame_path(project_dir, frame_id), encoding="utf-8") as f:
            current = f.read()
    except OSError:
        current = "(unreadable)"
    return (
        "\n[TWO-PHASE — PHASE B of 2] Phase A already wrote the `<style>` block "
        "and the `#root` body markup (current file inlined below). Write the "
        "timeline script now: every Scene becomes a timeline phase on the "
        "registered paused `tl`. Touch markup/styles only for small hooks the "
        "motion needs; do not redesign. Then reply done OK "
        f"{frame_id}.\n\n## Current file (compositions/frames/{frame_id}.html)\n\n"
        f"```html\n{current.rstrip()}\n```\n"
    )


def _degrade_suffix(note, remaining_s, text_out=False):
    end = (
        "Output the complete `<template>…</template>` directly in your FIRST "
        "turn — no tools, no summary."
        if text_out else
        "First edit in your FIRST turn; a few large Writes/Edits, then reply "
        "done OK."
    )
    return (
        f"\n[DEGRADED — stage deadline in ~{int(max(remaining_s, 0))}s] "
        f"Prior attempts failed ({(note or 'gate failed')[-600:]}). Build the "
        "SIMPLEST faithful version now: keep every Scene as one timeline phase "
        "with at most 1–2 simple tweens per element (rise/fade/scale-pop), a "
        "static layout per Scene, no 3D, no particles, no counters beyond a "
        "plain number swap. Do NOT Read anything — no recipe, no cut catalog. "
        "Priority: a valid file with every Scene present > visual richness. "
        f"{end}\n"
    )


def _hedge_suffix(text_out=False):
    """A hedge is a FAST fallback, not a repeat of the primary's full build.

    The primary is (by definition) slow/stuck — usually marathoning its thinking
    on a complex blueprint. Running the hedge on the identical full prompt at the
    same 64000 cap just reproduces the same marathon and truncates too (observed
    2026-11-23: hedge for frame 01 read the skeleton then burned 45k thinking and
    died with no Write). The hedge instead races a minimal-but-valid version at a
    low cap so it actually returns before the primary.
    """
    end = (
        "Output the complete `<template>…</template>` directly in your FIRST "
        "turn — no tools, no summary."
        if text_out else
        "Write in your FIRST turn, then reply done OK — no summary."
    )
    return (
        "\n[HEDGE — fast fallback] The primary attempt for this frame is running "
        "slow (long thinking). Do NOT re-run its full build — that just races the "
        "same marathon. Build the SIMPLEST fully-valid version as fast as "
        "possible: every Scene as one timeline phase, at most 1–2 simple tweens "
        "per element (rise/fade/scale-pop), static per-Scene layout, no 3D, no "
        "particles, no counters. Priority: a valid file with every Scene present "
        "> visual richness. Hard guardrails: (1) any `left: 50%` centered element "
        "MUST center via GSAP `xPercent: -50` when GSAP animates it (never mix "
        "CSS `transform` with GSAP), or CSS `transform: translateX(-50%)` when "
        "purely static (prefer flex/grid centering on its container); (2) quote "
        "every CSS-unit value in GSAP tweens (e.g. "
        "`y: \"2cqh\"`, never bare `y: 2cqh`); (3) NEVER render literal "
        "placeholders (`— figure —`, `{metric}`, `N%`) — use short qualitative "
        "labels when no number exists; (4) on shared-stage frames keep "
        "`.hf-stage-lockup` completely static/untouched and only fill `#stage-card`; "
        "(5) never tween `left`/`top`/`right`/`bottom`/`fontSize` in `tl.to`/`from`/`fromTo` — use `x`/`y`/`scale` only. "
        f"{end}\n"
    )


def _base_worker_env(logger):
    """P2-4 cap/effort overrides applied to normal worker attempts."""
    env = {"CLAUDE_CODE_SUBAGENT_EFFORT": "high"}
    raw_cap = os.environ.get(MAX_OUTPUT_ENV, "").strip()
    if raw_cap:
        cap = _env_positive_int(MAX_OUTPUT_ENV, 0, logger)
        if cap:
            env["CLAUDE_CODE_MAX_OUTPUT_TOKENS"] = str(cap)
    effort = os.environ.get(EFFORT_ENV, "").strip()
    if effort:
        if effort in _ALLOWED_EFFORTS:
            env["CLAUDE_CODE_EFFORT_LEVEL"] = effort
        else:
            logger.warning("invalid %s=%r ignored (allowed: %s)", EFFORT_ENV,
                           effort, ",".join(sorted(_ALLOWED_EFFORTS)))
    return env


def _trunc_retry_cap(base_env):
    try:
        base = int(base_env.get("CLAUDE_CODE_MAX_OUTPUT_TOKENS", "0"))
    except ValueError:
        base = 0
    return str(max(int(TRUNC_RETRY_MAX_OUTPUT), base))


class _StageStats:
    """Counters for the one-line stage summary (P1-4)."""

    def __init__(self, frame_ids):
        self.started = time.monotonic()
        self.frames = len(frame_ids)
        self.attempts = 0
        self.truncations = 0
        self.timeouts = 0
        self.salvages = 0
        self.degraded = 0
        self.hedges = 0
        self.hedge_wins = 0
        self.finished_at: dict[str, float] = {}

    def record(self, res):
        self.attempts += 1
        if res["rc"] == TRUNCATED_RC:
            self.truncations += 1
        elif res["rc"] == 124:
            self.timeouts += 1
        mode = res.get("mode")
        if mode == "salvage":
            self.salvages += 1
        elif mode == "degraded":
            self.degraded += 1
        elif mode == "hedge":
            self.hedges += 1

    def finish(self, fid):
        self.finished_at[fid] = time.monotonic() - self.started

    def line(self, ok, failed):
        crit = max(self.finished_at, key=self.finished_at.get) if self.finished_at else "-"
        crit_s = self.finished_at.get(crit, 0.0)
        return (
            f"frame-html stage summary frames={self.frames} ok={ok} "
            f"failed={failed} attempts={self.attempts} "
            f"truncations={self.truncations} salvages={self.salvages} "
            f"timeouts={self.timeouts} degraded={self.degraded} "
            f"hedges={self.hedges} hedge_wins={self.hedge_wins} "
            f"critical_path_frame={crit} critical_path_s={crit_s:.1f} "
            f"total_s={time.monotonic() - self.started:.1f}"
        )


def _prepare_hedge_dir(project_dir, fid, attempt_no):
    root = os.path.join(project_dir, HEDGE_DIR)
    os.makedirs(root, exist_ok=True)
    work = tempfile.mkdtemp(prefix=f"{fid}-{attempt_no}-", dir=root)
    os.makedirs(os.path.join(work, "compositions", "frames"), exist_ok=True)
    shutil.copyfile(_frame_path(project_dir, fid), _frame_path(work, fid))
    # P0-4: never copy interactive CLAUDE.md into hedge workdirs.
    for name in (FRAME_FILENAME, "AGENTS.md"):
        src = os.path.join(project_dir, name)
        if os.path.isfile(src):
            shutil.copyfile(src, os.path.join(work, name))
    return work


def _build_frame_html_driver(project_dir, logger):
    if _env_on(WAVE_MODE_ENV, default=False):
        return _build_frame_html_driver_waves(project_dir, logger)
    return _build_frame_html_driver_pipeline(project_dir, logger)


def _build_frame_html_driver_pipeline(project_dir, logger):
    """Per-frame pipeline: each frame retries independently (no wave barrier)."""
    log = logger.info if logger else lambda *a, **k: None
    env_logger = logger or logging.getLogger("frame-html")
    frame_ids = _frame_ids(project_dir)
    if not frame_ids:
        raise RuntimeError(f"no frame packets found under {project_dir}/{FRAME_PACKETS_DIR}")
    skeleton_mode = _env_on(SKELETON_ENV)
    _preflight_dispatch(project_dir, frame_ids, skeleton_mode)
    max_workers = _env_positive_int(
        "HTMLVIDEO_FRAME_HTML_MAX_CONCURRENCY", DEFAULT_MAX_WORKERS, env_logger)
    max_attempts = _env_positive_int(
        "HTMLVIDEO_FRAME_HTML_MAX_ATTEMPTS", DEFAULT_MAX_ATTEMPTS, env_logger)
    deadline_s = _env_positive_int(
        STAGE_DEADLINE_ENV, DEFAULT_STAGE_DEADLINE, env_logger)
    trunc_kill = _env_on(TRUNC_KILL_ENV)
    salvage_on = _env_on(SALVAGE_ENV)
    # TWO_PHASE default OFF (=1 enables); HEDGE default ON (=0 disables);
    # TEXT_OUT default ON (=0 rolls back to Read+Write tools; disabled when TWO_PHASE=1).
    two_phase = _env_on(TWO_PHASE_ENV, default=False) and skeleton_mode
    text_out_on = _env_on(TEXT_OUT_ENV, default=True) and not two_phase
    hedge_on = _env_on(HEDGE_ENV, default=True)
    explicit_hedge_env = bool(os.environ.get(HEDGE_AFTER_ENV, "").strip())
    hedge_after = _env_positive_int(HEDGE_AFTER_ENV, DEFAULT_HEDGE_AFTER, env_logger)
    long_hedge_after = _env_positive_int(
        LONG_FRAME_HEDGE_AFTER_ENV, DEFAULT_LONG_FRAME_HEDGE_AFTER, env_logger
    )
    frame_hedge_after = {
        fid: _effective_hedge_after(
            _frame_duration_seconds(project_dir, fid),
            hedge_after,
            long_hedge_after,
            explicit_base_env=explicit_hedge_env,
        )
        for fid in frame_ids
    }
    hedge_max_output = str(_env_positive_int(
        HEDGE_MAX_OUTPUT_ENV, int(HEDGE_MAX_OUTPUT), env_logger))
    max_hedges = _env_positive_int(MAX_HEDGES_ENV, DEFAULT_MAX_HEDGES, env_logger)
    raw_hedge_effort = os.environ.get(HEDGE_EFFORT_ENV, "").strip()
    if raw_hedge_effort and raw_hedge_effort in _ALLOWED_EFFORTS:
        hedge_effort = raw_hedge_effort
    else:
        if raw_hedge_effort:
            env_logger.warning(
                "invalid %s=%r ignored (allowed: %s); using %s",
                HEDGE_EFFORT_ENV, raw_hedge_effort, sorted(_ALLOWED_EFFORTS),
                DEFAULT_HEDGE_EFFORT,
            )
        hedge_effort = DEFAULT_HEDGE_EFFORT
    slim_keep_snippets = _env_on(SLIM_KEEP_SNIPPETS_ENV, default=True)
    degrade_on = _env_on(DEGRADE_ENV)
    degrade_window = _env_positive_int(
        DEGRADE_WINDOW_ENV, DEFAULT_DEGRADE_WINDOW, env_logger)
    base_env = _base_worker_env(env_logger)
    worker_cap = base_env.get("CLAUDE_CODE_MAX_OUTPUT_TOKENS") or _resolve_profile(
        "frame_html", env_logger).get("max_output") or "-"
    stats = _StageStats(frame_ids)
    started = stats.started
    log(
        "frame-html driver start mode=pipeline frames=%s skeleton=%s "
        "text_out=%s max_attempts=%s deadline=%ss trunc_kill=%s salvage=%s "
        "two_phase=%s worker_cap=%s hedge=%s(after=%ss,max=%s,effort=%s,timeout=%ss) degrade=%s(window=%ss) "
        "env_override=%s",
        len(frame_ids), skeleton_mode, text_out_on, max_attempts, deadline_s,
        trunc_kill, salvage_on, two_phase, worker_cap, hedge_on, hedge_after,
        max_hedges, hedge_effort, HEDGE_TIMEOUT, degrade_on, degrade_window,
        {k: v for k, v in base_env.items() if k != "CLAUDE_CODE_SUBAGENT_EFFORT"} or "-",
    )

    def call(workdir, prompt, extra_env, label, cancel_event=None, **kw):
        if trunc_kill:
            kw["session_id"] = str(uuid.uuid4())
            kw["trunc_kill"] = True
        if cancel_event is not None:
            kw["cancel_event"] = cancel_event
        return run_claude_result(
            workdir, prompt, logger,
            extra_env=extra_env, skill="frame_html", label=label, **kw)

    def run_attempt(fid, attempt_no, note, prev_rc, mode,
                    workdir=None, cancel_event=None, remaining=None):
        """mode ∈ normal | salvage | degraded | hedge (hedge runs in workdir)."""
        wd = workdir or project_dir
        frame_path = _frame_path(wd, fid)
        hash_before = _file_hash(frame_path)
        extra_env = dict(base_env)
        kw = {}
        label = f"{fid}#{attempt_no}" + ("" if mode == "normal" else f"-{mode}")
        phased = two_phase and mode == "normal" and attempt_no == 1
        use_text_out = text_out_on and not phased and mode != "salvage"
        if mode == "salvage":
            prompt = _salvage_prompt(fid, project_dir, note or "cut off")
            extra_env["CLAUDE_CODE_MAX_OUTPUT_TOKENS"] = SALVAGE_MAX_OUTPUT
            kw["max_turns"] = SALVAGE_MAX_TURNS
            kw["timeout"] = SALVAGE_TIMEOUT
        else:
            dispatch_text = _load_dispatch_text(project_dir, fid)
            keep_snips = True if mode == "normal" else slim_keep_snippets
            dispatch_text = _minimal_dispatch_text(
                dispatch_text, keep_snippets=keep_snips)
            recipes_mode = _recipes_mode(dispatch_text)
            prompt = _worker_prompt(
                fid, skeleton_mode, project_dir=project_dir,
                dispatch_text=dispatch_text, text_out=use_text_out, workdir=wd,
            )
            if use_text_out:
                if mode in ("degraded", "hedge") or recipes_mode in ("full", "snippets"):
                    kw["tools"] = ""
                    kw["max_turns"] = TEXT_OUT_MAX_TURNS
                else:
                    # index-only (recipes off): allow Read for first-turn recipe batch
                    kw["tools"] = "Read"
                    kw["max_turns"] = 6
            if mode == "degraded":
                prompt += _degrade_suffix(note, remaining or 0, text_out=use_text_out)
                extra_env["CLAUDE_CODE_MAX_OUTPUT_TOKENS"] = DEGRADE_MAX_OUTPUT
                if not use_text_out:
                    kw["max_turns"] = DEGRADE_MAX_TURNS
                kw["timeout"] = max(DEGRADE_MIN_TIMEOUT, int(remaining or 0))
            elif mode == "hedge":
                prompt += _hedge_suffix(text_out=use_text_out)
                extra_env["CLAUDE_CODE_MAX_OUTPUT_TOKENS"] = hedge_max_output
                extra_env["CLAUDE_CODE_EFFORT_LEVEL"] = hedge_effort
                if not use_text_out:
                    kw["max_turns"] = HEDGE_MAX_TURNS
                kw["timeout"] = HEDGE_TIMEOUT
            elif note:
                prompt += _redispatch_suffix(note, text_out=use_text_out)
                # P0-3 (2026-12-16): mechanical self-check retries (non-truncation,
                # non-timeout) only fix a single mechanical lint error — drop effort
                # to low for fast 12-18s turnaround unless caller pinned an effort.
                if (
                    mode == "normal"
                    and attempt_no >= 2
                    and prev_rc == 0
                    and "CLAUDE_CODE_EFFORT_LEVEL" not in base_env
                ):
                    extra_env["CLAUDE_CODE_EFFORT_LEVEL"] = "low"
            if mode not in ("degraded", "hedge") and prev_rc == TRUNCATED_RC:
                extra_env["CLAUDE_CODE_MAX_OUTPUT_TOKENS"] = _trunc_retry_cap(base_env)
        if phased:
            env_a = dict(extra_env, CLAUDE_CODE_MAX_OUTPUT_TOKENS=TWO_PHASE_A_MAX_OUTPUT)
            rc, text = call(wd, prompt + _phase_a_suffix(fid), env_a,
                            f"{label}-A", cancel_event,
                            max_turns=TWO_PHASE_A_MAX_TURNS)
            if rc == 0:
                rc, text = call(wd, prompt + _phase_b_suffix(fid, wd), extra_env,
                                f"{label}-B", cancel_event)
        else:
            # In text-out mode the model never touches disk directly (Python
            # writes `frame_path` in `wd`), so keeping cwd=project_dir preserves
            # the <system-reminder> Primary working directory and hits the shared
            # prompt prefix cache instead of busting it on a temp hedge dir.
            cli_cwd = project_dir if use_text_out else wd
            rc, text = call(cli_cwd, prompt, extra_env, label, cancel_event, **kw)
        if use_text_out:
            done = (rc == 0) and _extract_and_write_frame_html(frame_path, text)
        else:
            done = _worker_done_ok(fid, text)
            if done:
                _normalize_frame_file(frame_path)
        sc_ok, sc_out = _run_frame_selfcheck(wd, fid)
        ok = rc == 0 and done and sc_ok and os.path.isfile(frame_path)
        if ok and mode != "hedge":
            _mark_animated_storyboard(project_dir, fid)
        changed = _file_hash(frame_path) != hash_before
        return {
            "fid": fid, "rc": rc, "text": text, "sc_ok": sc_ok, "sc_out": sc_out,
            "done": done, "ok": ok, "changed": changed,
            "salvage": mode == "salvage", "mode": mode, "phased": phased,
            "text_out": use_text_out,
        }

    attempts = {fid: 0 for fid in frame_ids}
    notes: dict[str, str] = {}
    failed: dict[str, str] = {}
    ok_set: set[str] = set()
    running: dict = {}   # future -> {fid, role, started, hash0, cancel, ...}
    races: dict = {}     # fid -> {primary, hedge, winner, workdir}
    hedged: set[str] = set()
    pool = ThreadPoolExecutor(max_workers=max_workers + (max_hedges if hedge_on else 0))

    def submit(fid, n, note, prev_rc, mode, remaining=None):
        cancel = threading.Event() if hedge_on else None
        fut = pool.submit(run_attempt, fid, n, note, prev_rc, mode,
                          None, cancel, remaining)
        running[fut] = {
            "fid": fid, "role": "primary", "started": time.monotonic(),
            "hash0": _file_hash(_frame_path(project_dir, fid)), "cancel": cancel,
            "n": n, "note": note, "prev_rc": prev_rc, "mode": mode,
        }

    def maybe_hedge():
        now = time.monotonic()
        if now - started >= deadline_s:
            return
        active_hedges = sum(1 for i in running.values() if i["role"] == "hedge")
        if active_hedges >= max_hedges:
            return
        primaries = sorted(
            ((f, i) for f, i in list(running.items()) if i["role"] == "primary"),
            key=lambda pair: (pair[1]["started"], pair[1]["fid"]),
        )
        for prim, info in primaries:
            if active_hedges >= max_hedges:
                break
            fid = info["fid"]
            if fid in hedged or fid in races or fid in ok_set:
                continue
            fid_hedge_after = frame_hedge_after.get(fid, hedge_after)
            if info["mode"] == "salvage" or now - info["started"] < fid_hedge_after:
                continue
            if _file_hash(_frame_path(project_dir, fid)) != info["hash0"]:
                continue  # the primary already wrote — no hedge
            hedged.add(fid)
            work = _prepare_hedge_dir(project_dir, fid, info["n"])
            cancel = threading.Event()
            fut = pool.submit(run_attempt, fid, info["n"], info["note"],
                              info["prev_rc"], "hedge", work, cancel, None)
            running[fut] = {"fid": fid, "role": "hedge", "started": now,
                            "hash0": None, "cancel": cancel}
            races[fid] = {"primary": prim, "hedge": fut, "winner": None,
                          "workdir": work}
            active_hedges += 1
            log("hedge start %s after %ss without a Write (workdir=%s)",
                fid, int(now - info["started"]), work)

    def finish_ok(fid, kind, n):
        ok_set.add(fid)
        stats.finish(fid)
        log("worker ok %s (%s %s/%s selfcheck=PASS)", fid, kind, n, max_attempts)

    def end_race(fid):
        race = races.pop(fid, None)
        if race:
            shutil.rmtree(race["workdir"], ignore_errors=True)

    def promote_hedge(fid):
        race = races[fid]
        shutil.copyfile(_frame_path(race["workdir"], fid),
                        _frame_path(project_dir, fid))
        sc_ok, sc_out = _run_frame_selfcheck(project_dir, fid)
        if not sc_ok:
            log("hedge promote %s failed selfcheck: %s", fid, sc_out[-300:])
            return False
        _mark_animated_storyboard(project_dir, fid)
        stats.hedge_wins += 1
        return True

    def on_race_result(fid, role, res):
        """None = consumed by the race; otherwise the primary's result, to run
        through the normal fail/retry path."""
        race = races[fid]
        other = race["hedge"] if role == "primary" else race["primary"]
        other_live = other in running
        if race["winner"] == "primary":
            end_race(fid)  # the cancelled hedge returned
            return None
        if race["winner"] == "hedge":  # the primary returned after losing
            if res["ok"] or promote_hedge(fid):
                end_race(fid)
                finish_ok(fid, "attempt" if res["ok"] else "hedge", attempts[fid])
                return None
            end_race(fid)
            return res
        if res["ok"]:
            race["winner"] = role
            if role == "primary":
                if other_live:
                    running[other]["cancel"].set()
                else:
                    end_race(fid)
                finish_ok(fid, "attempt", attempts[fid])
                return None
            if other_live:
                log("hedge won %s — cancelling primary", fid)
                running[other]["cancel"].set()
                return None  # promoted once the primary is gone
            promoted = promote_hedge(fid)
            prim_res = race.get("primary_res")
            end_race(fid)
            if promoted:
                finish_ok(fid, "hedge", attempts[fid])
                return None
            return prim_res
        if role == "primary":
            race["primary_res"] = res
        if other_live:
            sc_detail = ""
            if not res["sc_ok"] and res.get("sc_out"):
                fail_lines = [
                    ln.strip() for ln in res["sc_out"].splitlines()
                    if "[FAIL]" in ln
                ]
                snippet = " | ".join(fail_lines[:3]) if fail_lines else res["sc_out"].strip()[-240:]
                sc_detail = f" detail={snippet}"
            log(
                "race member %s/%s failed rc=%s done_ok=%s selfcheck=%s%s — waiting on the other",
                fid, role, res["rc"], res["done"],
                "PASS" if res["sc_ok"] else "FAIL", sc_detail,
            )
            return None
        prim_res = race.get("primary_res", res)
        end_race(fid)
        return prim_res

    try:
        raw_warmup = (
            os.environ.get(FRAME_HTML_WARMUP_ENV, "").strip()
            or os.environ.get(PREFIX_WARMUP_ENV, "").strip()
        )
        try:
            warmup_s = float(raw_warmup) if raw_warmup else DEFAULT_PREFIX_WARMUP_SECONDS
        except ValueError:
            warmup_s = DEFAULT_PREFIX_WARMUP_SECONDS
        raw_stagger = os.environ.get(FRAME_HTML_STAGGER_ENV, "").strip()
        try:
            stagger_s = float(raw_stagger) if raw_stagger else DEFAULT_LAUNCH_STAGGER_SECONDS
        except ValueError:
            stagger_s = DEFAULT_LAUNCH_STAGGER_SECONDS
        for idx, fid in enumerate(frame_ids):
            if idx >= 2 and stagger_s > 0 and running:
                wait(list(running), timeout=stagger_s, return_when=FIRST_COMPLETED)
            attempts[fid] = 1
            submit(fid, 1, None, None, "normal")
            if idx == 0 and len(frame_ids) > 1 and warmup_s > 0:
                wait(list(running), timeout=warmup_s)
        while running:
            done_set, _ = wait(
                list(running), return_when=FIRST_COMPLETED,
                timeout=HEDGE_POLL_SECONDS if hedge_on else None)
            for fut in done_set:
                info = running.pop(fut)
                fid, role = info["fid"], info["role"]
                res = fut.result()
                stats.record(res)
                if fid in races:
                    res = on_race_result(fid, role, res)
                    if res is None:
                        continue
                elif role == "hedge":
                    continue
                n = attempts[fid]
                kind = res["mode"] if res["mode"] != "normal" else "attempt"
                if res["ok"]:
                    finish_ok(fid, kind, n)
                    continue
                log(
                    "worker fail %s rc=%s done_ok=%s selfcheck=%s changed=%s "
                    "(%s %s/%s)",
                    fid, res["rc"], res["done"],
                    "PASS" if res["sc_ok"] else "FAIL", res["changed"],
                    kind, n, max_attempts,
                )
                note = _failure_note(
                    fid, res["rc"], res["text"], res["sc_ok"], res["sc_out"],
                    text_out=res.get("text_out", False))
                notes[fid] = note
                if n >= max_attempts:
                    failed[fid] = note
                    stats.finish(fid)
                    continue
                elapsed = time.monotonic() - started
                if elapsed >= deadline_s:
                    failed[fid] = (
                        f"{note} | stage deadline {deadline_s}s reached "
                        f"(elapsed {int(elapsed)}s) — no new attempt")
                    stats.finish(fid)
                    log("stage deadline reached; not retrying %s", fid)
                    continue
                salvage = (
                    salvage_on
                    and not res["salvage"]
                    and res["rc"] in (124, TRUNCATED_RC)
                    and res["changed"]
                    and _salvageable(res["sc_ok"], res["sc_out"])
                )
                remaining = deadline_s - elapsed
                # After a hard truncation on retry >= 2 (i.e. even the 64000 cap
                # truncated), switch the final attempt to slim degraded mode so
                # it sheds complex blueprint/recipes instead of repeating the stall.
                force_degrade = (
                    degrade_on
                    and (
                        remaining < degrade_window
                        or (res["rc"] == TRUNCATED_RC and n >= 2)
                    )
                )
                mode = "salvage" if salvage else (
                    "degraded" if force_degrade else "normal")
                attempts[fid] = n + 1
                log("retry %s as %s %s/%s degraded=%s remaining=%ss", fid,
                    "attempt" if mode == "normal" else mode, n + 1,
                    max_attempts, int(mode == "degraded"), int(remaining))
                submit(fid, n + 1, note, res["rc"], mode, remaining)
            if hedge_on:
                maybe_hedge()
    except BaseException:
        for fut, info in running.items():
            if info.get("cancel") is not None:
                info["cancel"].set()
            fut.cancel()
        raise
    finally:
        pool.shutdown(wait=True)
        for fid in list(races):
            end_race(fid)
        log("%s", stats.line(len(ok_set), len(failed)))
    if failed:
        reasons = ", ".join(f"{fid}: {failed[fid]}" for fid in sorted(failed))
        raise RuntimeError(
            f"frames still broken after {max_attempts} attempts: {reasons}")


def _build_frame_html_driver_waves(project_dir, logger):
    """Legacy wave loop (HTMLVIDEO_FRAME_HTML_WAVE_MODE=1 rollback)."""
    log = logger.info if logger else lambda *a, **k: None
    frame_ids = _frame_ids(project_dir)
    if not frame_ids:
        raise RuntimeError(f"no frame packets found under {project_dir}/{FRAME_PACKETS_DIR}")
    skeleton_mode = _env_on(SKELETON_ENV)
    _preflight_dispatch(project_dir, frame_ids, skeleton_mode)
    max_workers = _env_positive_int(
        "HTMLVIDEO_FRAME_HTML_MAX_CONCURRENCY", DEFAULT_MAX_WORKERS,
        logger or logging.getLogger("frame-html"))
    max_attempts = _env_positive_int(
        "HTMLVIDEO_FRAME_HTML_MAX_ATTEMPTS", DEFAULT_MAX_ATTEMPTS,
        logger or logging.getLogger("frame-html"))
    remaining = list(frame_ids)
    notes: dict[str, str] = {}
    stats = _StageStats(frame_ids)
    log(
        "frame-html driver start frames=%s skeleton=%s max_attempts=%s",
        len(remaining), skeleton_mode, max_attempts,
    )
    for attempt in range(max_attempts):
        def run_one(fid):
            prompt = _worker_prompt(
                fid, skeleton_mode, project_dir=project_dir)
            if notes.get(fid):
                prompt += _redispatch_suffix(notes[fid])
            rc, text = run_claude_result(
                project_dir, prompt, logger,
                extra_env={"CLAUDE_CODE_SUBAGENT_EFFORT": "high"},
                skill="frame_html",
                label=fid)
            return fid, rc, text

        failures: dict[str, tuple[int, str | None, bool, str]] = {}
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            for fid, rc, text in pool.map(run_one, remaining):
                frame_path = os.path.join(
                    project_dir, "compositions", "frames", f"{fid}.html")
                stats.record({"rc": rc, "mode": "normal"})
                sc_ok, sc_out = _run_frame_selfcheck(project_dir, fid)
                done = _worker_done_ok(fid, text)
                ok = (
                    rc == 0
                    and done
                    and sc_ok
                    and os.path.isfile(frame_path)
                )
                if ok:
                    _mark_animated_storyboard(project_dir, fid)
                    remaining.remove(fid)
                    stats.finish(fid)
                    log(
                        "worker ok %s (attempt %s/%s selfcheck=PASS)",
                        fid, attempt + 1, max_attempts,
                    )
                else:
                    failures[fid] = (rc, text, sc_ok, sc_out)
                    log(
                        "worker fail %s rc=%s done_ok=%s selfcheck=%s "
                        "(attempt %s/%s)",
                        fid, rc, done, "PASS" if sc_ok else "FAIL",
                        attempt + 1, max_attempts,
                    )
        if not remaining:
            break
        notes = {
            fid: _failure_note(fid, rc, text, sc_ok, sc_out)
            for fid, (rc, text, sc_ok, sc_out) in failures.items()
        }
        log("retry pending=%s after attempt %s", remaining, attempt + 1)
    for fid in remaining:
        stats.finish(fid)
    log("%s", stats.line(len(frame_ids) - len(remaining), len(remaining)))
    if remaining:
        reasons = ", ".join(
            f"{fid}: {notes.get(fid, 'unresolved')}" for fid in sorted(remaining))
        raise RuntimeError(
            f"frames still broken after {max_attempts} attempts: {reasons}")
