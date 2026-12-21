"""Regression tests for 2026-12-16 post-1211 review & optimization plan
(excluding P0-1 GPU render, P0-2 TTS concurrency, and P2-2 BGM/SFX).
"""

import json
import logging
import os
import re
import subprocess
import tempfile
import time
import unittest
from unittest import mock

from PIL import Image, ImageDraw

from html_utility import claude_cli, create_pipeline, frame_html, verify, visual
from utility import quic_http_transport


def _run_selfcheck(html: str, name: str = "01-test.html") -> subprocess.CompletedProcess:
    with tempfile.TemporaryDirectory() as td:
        fp = os.path.join(td, name)
        with open(fp, "w", encoding="utf-8") as fh:
            fh.write(html)
        return subprocess.run(
            ["node", "/app/scripts/frame-selfcheck.mjs", fp],
            capture_output=True,
            text=True,
        )


class Test20261216Optimizations(unittest.TestCase):
    # ------------------------------------------------------------------
    # Regression 1 (P0-3): abs_zero_xpercent_center double false positive
    # ------------------------------------------------------------------
    def test_reg1_wide_pan_world_exempt_and_selector_scoped(self):
        # Attempt 1 shape (Run 4 F6): .f6-world { left: 0; width: 200% } + fromTo(0 -> -50)
        html_pan = """<template>
<div id="root" data-composition-id="06-pan" data-width="1920" data-height="1080" data-duration="6.0">
  <div class="clip bg" data-start="0" data-duration="6.0" data-track-index="0"></div>
  <div class="clip hero" data-start="0" data-duration="6.0" data-track-index="1">
    <div class="f6-world"><div class="f6-badge">Backyard</div></div>
  </div>
</div>
<style>
#root { position: relative; width: 100cqw; height: 100cqh; overflow: hidden; font-family: "Inter", sans-serif; color: #1A1A1A; }
.bg { position: absolute; inset: 0; background: #F5F5F0; }
.hero { position: absolute; inset: 0; }
.f6-world { position: absolute; top: 0; left: 0; width: 200%; height: 100%; }
.f6-badge { position: absolute; left: 50%; top: 50%; }
</style>
<script src="https://cdn.jsdelivr.net/npm/gsap@3.14.2/dist/gsap.min.js"></script>
<script>
const tl = gsap.timeline({ paused: true });
window.__timelines = window.__timelines || {};
window.__timelines["06-pan"] = tl;
tl.set(".f6-badge", { xPercent: -50, yPercent: -50 }, 0);
tl.fromTo(".f6-world", { xPercent: 0 }, { xPercent: -50, duration: 2.0, ease: "power2.inOut" }, 1.5);
</script>
</template>"""
        r1 = _run_selfcheck(html_pan, "06-pan.html")
        self.assertEqual(r1.returncode, 0, r1.stdout + r1.stderr)

        # Attempt 2 shape: .f6-world referenced only via querySelector while OTHER element uses xPercent: -50
        html_unrelated = html_pan.replace(
            'width: 200%;',
            'width: 80%;',
        ).replace(
            'tl.fromTo(".f6-world", { xPercent: 0 }, { xPercent: -50, duration: 2.0, ease: "power2.inOut" }, 1.5);',
            'const el = document.querySelector(".f6-world"); tl.to(".f6-badge", { autoAlpha: 1, duration: 0.4 }, 0.2);',
        )
        r2 = _run_selfcheck(html_unrelated, "06-pan.html")
        self.assertEqual(r2.returncode, 0, r2.stdout + r2.stderr)

        # Real bug still caught: narrow absolute left:0 element directly targeted with xPercent: -50
        html_bug = html_pan.replace(
            '.f6-world { position: absolute; top: 0; left: 0; width: 200%; height: 100%; }',
            '.f6-world { position: absolute; top: 0; left: 0; width: 40cqw; height: 20cqh; }',
        ).replace(
            'tl.fromTo(".f6-world", { xPercent: 0 }, { xPercent: -50, duration: 2.0, ease: "power2.inOut" }, 1.5);',
            'tl.set(".f6-world", { xPercent: -50 }, 0);',
        )
        r3 = _run_selfcheck(html_bug, "06-pan.html")
        self.assertNotEqual(r3.returncode, 0)
        self.assertIn("abs_zero_xpercent_center", r3.stdout + r3.stderr)

    # ------------------------------------------------------------------
    # Regression 2 (P0-3): swapped #id/.class autofix + GSAP missing_dom_selector
    # ------------------------------------------------------------------
    def test_reg2_swapped_id_class_autofix_and_gsap_missing_dom_selector(self):
        raw = """<template>
<div id="root" data-composition-id="03-tap" data-width="1920" data-height="1080" data-duration="5.0">
  <div class="clip bg" data-start="0" data-duration="5.0" data-track-index="0"></div>
  <div class="clip hero" data-start="0" data-duration="5.0" data-track-index="1">
    <div class="t03-wall-empty">AWAITING PHONE</div>
    <div id="t03-mirror">PLAY</div>
  </div>
</div>
<style>
#root { position: relative; width: 100cqw; height: 100cqh; overflow: hidden; font-family: "Inter", sans-serif; color: #1A1A1A; }
.bg { position: absolute; inset: 0; background: #F5F5F0; }
.hero { position: absolute; inset: 0; }
</style>
<script src="https://cdn.jsdelivr.net/npm/gsap@3.14.2/dist/gsap.min.js"></script>
<script>
const tl = gsap.timeline({ paused: true });
window.__timelines = window.__timelines || {};
window.__timelines["03-tap"] = tl;
tl.to("#t03-wall-empty", { autoAlpha: 0, duration: 0.3 }, 2.35);
tl.to([".t03-mirror"], { autoAlpha: 1, duration: 0.3 }, 2.42);
</script>
</template>"""
        # Raw fails selfcheck on both missing GSAP selectors
        r_raw = _run_selfcheck(raw, "03-tap.html")
        self.assertNotEqual(r_raw.returncode, 0)
        self.assertIn("missing_dom_selector", r_raw.stdout + r_raw.stderr)
        self.assertIn("#t03-wall-empty", r_raw.stdout + r_raw.stderr)
        self.assertIn(".t03-mirror", r_raw.stdout + r_raw.stderr)

        # _normalize_frame_html deterministically swaps both and passes selfcheck
        cleaned, notes = frame_html._normalize_frame_html(raw)
        self.assertIn("swapped-id-class=2", notes)
        self.assertIn('tl.to(".t03-wall-empty"', cleaned)
        self.assertIn('tl.to(["#t03-mirror"]', cleaned)
        r_clean = _run_selfcheck(cleaned, "03-tap.html")
        self.assertEqual(r_clean.returncode, 0, r_clean.stdout + r_clean.stderr)

        # Truly missing selector is not swapped and is caught by missing_dom_selector
        missing = cleaned.replace('".t03-wall-empty"', '"#totally-missing"')
        cleaned2, notes2 = frame_html._normalize_frame_html(missing)
        self.assertNotIn("swapped-id-class", " ".join(notes2))
        r_miss = _run_selfcheck(cleaned2, "03-tap.html")
        self.assertNotEqual(r_miss.returncode, 0)
        self.assertIn("missing_dom_selector", r_miss.stdout + r_miss.stderr)
        self.assertIn("#totally-missing", r_miss.stdout + r_miss.stderr)

    # ------------------------------------------------------------------
    # Regression 3 (P0-3): delayed fromTo with immediateRender:false auto-hide
    # ------------------------------------------------------------------
    def test_reg3_delayed_fromto_with_immediate_render_false_gets_t0_hide(self):
        html = """<template>
<div id="root" data-composition-id="05-price" data-width="1920" data-height="1080" data-duration="6.0">
  <div class="clip bg" data-start="0" data-duration="6.0" data-track-index="0"></div>
  <div class="clip hero" data-start="0" data-duration="6.0" data-track-index="1">
    <div class="x-badge">Step Three</div>
  </div>
</div>
<style>
#root { position: relative; width: 100cqw; height: 100cqh; overflow: hidden; font-family: "Inter", sans-serif; color: #1A1A1A; }
.bg { position: absolute; inset: 0; background: #F5F5F0; }
.hero { position: absolute; inset: 0; }
</style>
<script src="https://cdn.jsdelivr.net/npm/gsap@3.14.2/dist/gsap.min.js"></script>
<script>
const tl = gsap.timeline({ paused: true });
window.__timelines = window.__timelines || {};
window.__timelines["05-price"] = tl;
tl.fromTo(".x-badge", { autoAlpha: 0, y: 12 }, { autoAlpha: 1, y: 0, duration: 0.4, immediateRender: false }, 0.6);
</script>
</template>"""
        # Raw fails selfcheck with fromto_immediate_render_false_unhidden
        r_raw = _run_selfcheck(html, "05-price.html")
        self.assertNotEqual(r_raw.returncode, 0)
        self.assertIn("fromto_immediate_render_false_unhidden", r_raw.stdout + r_raw.stderr)

        # Normalized prepends tl.set(".x-badge", { autoAlpha: 0 }, 0) and passes selfcheck
        cleaned, notes = frame_html._normalize_frame_html(html)
        self.assertIn("delayed-fromto-imm-false=1", notes)
        self.assertIn('tl.set(".x-badge", { autoAlpha: 0 }, 0);', cleaned)
        r_clean = _run_selfcheck(cleaned, "05-price.html")
        self.assertEqual(r_clean.returncode, 0, r_clean.stdout + r_clean.stderr)

    # ------------------------------------------------------------------
    # Regression 4 (P0-4): _lock_stage_card_background never leaves white-on-white
    # ------------------------------------------------------------------
    def test_reg4_lock_stage_card_strips_paired_light_text_and_border(self):
        html = """<template>
<div id="root"><div id="stage-card" class="clip hf-stage-card"><span>Mechanism</span></div></div>
<style>
#stage-card { position: absolute; width: 88cqw; background: #FAF9F5; border: 1px solid rgba(20,20,19,0.14); color: #141413; }
#stage-card { background: #181715; border-color: rgba(250, 249, 245, 0.16); color: #FAF9F5; gap: 1.4cqh; }
</style>
</template>"""
        cleaned, notes = frame_html._normalize_frame_html(html)
        self.assertIn("stage-card-bg-lock=1", notes)
        self.assertNotIn("#181715", cleaned)
        self.assertNotIn("rgba(250, 249, 245, 0.16)", cleaned)
        # Skeleton rule keeps #FAF9F5 bg + #141413 ink; secondary rule lost its light color override
        rules = re.findall(r"#stage-card\s*\{([^}]+)\}", cleaned)
        self.assertEqual(len(rules), 2)
        self.assertIn("background: #FAF9F5", rules[0])
        self.assertNotIn("#FAF9F5", rules[1])
        self.assertIn("gap: 1.4cqh", rules[1])

        # Visual Phase A prompt explicitly enforces surface consistency
        prompt_a = visual._build_design_prompt(
            "## Frame 1\n- scene: Hook\n- duration: 5s\n", ["1"], is_portrait=True
        )
        self.assertIn("Surface consistency", prompt_a)
        self.assertIn("NEVER assign dark surface fills", prompt_a)

    # ------------------------------------------------------------------
    # Regression 5 (P1-3): inline multi-Scene split + >=2 Scenes gate
    # ------------------------------------------------------------------
    def test_reg5_inline_multi_scene_split_and_min_two_scenes_gate(self):
        reply_inline = (
            "done OK 9\n"
            "- blueprint: compose\n"
            "- focal: closing summary card\n"
            "- roles: card = foreground · ground = background\n"
            "- rules: gsap-effects\n"
            "Scene 1 (0.0–1.7s): Card enters `gsap-effects`. "
            "Scene 2 (1.7–3.3s): Three checks settle. "
            "Scene 3 (3.3–5.364s): Closing headline locks.\n"
        )
        self.assertIsNone(visual._diagnose_worker_reply("9", reply_inline))
        additions = visual._parse_worker_additions("9", reply_inline)
        self.assertIsNotNone(additions)
        scene_lines = [l for l in additions.splitlines() if l.startswith("Scene ")]
        self.assertEqual(len(scene_lines), 3)
        # _normalize_scene_windows must NOT extend Scene 1 to 5.364s
        normed, fixes = visual._normalize_scene_windows(additions, duration=5.364)
        self.assertIn("Scene 1 (0.0–1.7s):", normed)
        self.assertIn("Scene 3 (3.3–5.364s):", normed)
        self.assertEqual(fixes, [])

        # Only 1 Scene line is rejected by _diagnose_worker_reply
        single_scene = (
            "done OK 9\n"
            "- focal: closing card\n"
            "- roles: card = foreground\n"
            "- rules: gsap-effects\n"
            "Scene 1 (0.0–5.364s): Everything at once.\n"
        )
        err = visual._diagnose_worker_reply("9", single_scene)
        self.assertIsNotNone(err)
        self.assertIn("at least 2", err)

    # ------------------------------------------------------------------
    # Regression 6 (P0-3 / P1-1 / P1-2): low effort on mechanical retry & defaults
    # ------------------------------------------------------------------
    def test_reg6_defaults_and_low_effort_on_mechanical_retry(self):
        # Frame HTML safety cap MUST stay 48000
        self.assertEqual(claude_cli._PROFILES["frame_html"]["max_output"], "48000")
        self.assertEqual(frame_html.DEFAULT_HEDGE_AFTER, 80)
        self.assertEqual(frame_html.DEFAULT_PREFIX_WARMUP_SECONDS, 4.8)
        self.assertEqual(frame_html.DEFAULT_LAUNCH_STAGGER_SECONDS, 0.45)
        self.assertEqual(visual.DEFAULT_PREFIX_WARMUP_SECONDS, 3.0)
        self.assertEqual(visual.DEFAULT_LAUNCH_STAGGER_SECONDS, 0.35)

        # Verify visual Phase B prompt includes brief thinking guidance and CTA non-sparse rule
        wp = visual._build_worker_prompt("8", "## Frame 8\n- duration: 5s\n", "## Video direction\n")
        self.assertIn("Keep thinking brief (<800 words)", wp)
        self.assertIn("summary/CTA frames inside `#stage-card`", wp)

        # Verify frame_html retry (attempt >= 2, prev_rc == 0) injects effort=low
        with tempfile.TemporaryDirectory() as td:
            os.makedirs(os.path.join(td, ".hyperframes", "frame-packets"))
            os.makedirs(os.path.join(td, "compositions", "frames"))
            with open(os.path.join(td, "hyperframes.json"), "w") as f:
                f.write("{}")
            with open(os.path.join(td, "frame.md"), "w") as f:
                f.write("# frame\n")
            with open(os.path.join(td, "STORYBOARD.md"), "w") as f:
                f.write(
                    "## Video direction\n\n## Frame 1\n"
                    "- src: compositions/frames/01-hook.html\n"
                    "- status: outline\n"
                )
            with open(os.path.join(td, "index.html"), "w") as f:
                f.write('<div data-composition-src="compositions/frames/01-hook.html"></div>')
            with open(os.path.join(td, ".hyperframes", "frame-packets", "_role.md"), "w") as f:
                f.write("role\n")
            with open(os.path.join(td, "compositions", "frames", "01-hook.html"), "w") as f:
                f.write("<!-- skeleton-v1 --><template></template>")
            with open(os.path.join(td, ".hyperframes", "frame-packets", "01-hook.md"), "w") as f:
                f.write("# 01-hook\n")
            with open(os.path.join(td, ".hyperframes", "frame-packets", "01-hook.dispatch.md"), "w") as f:
                f.write("## Role\ncard\n\n# Dispatch: 01-hook\n\n## Rule recipes (snippets)\n### x\n")

            seen_envs = []
            tpl = (
                '<template><div id="root" data-composition-id="01-hook" data-duration="4"></div>'
                '<style>.bg{position:absolute;inset:0}</style>'
                '<script>window.__timelines={};window.__timelines["01-hook"]=gsap.timeline();</script></template>'
            )

            def fake_claude(wd, prompt, logger, extra_env=None, skill=None, label=None, **kw):
                seen_envs.append((label, dict(extra_env or {})))
                return 0, tpl

            sc_results = [(False, "[FAIL] minor selfcheck error"), (True, "PASS")]
            with mock.patch.dict(os.environ, {
                "HTMLVIDEO_FRAME_HTML_DRIVER": "1",
                "HTMLVIDEO_FRAME_HTML_SKELETON": "1",
                "HTMLVIDEO_FRAME_HTML_HEDGE": "0",
                "HTMLVIDEO_FRAME_HTML_TWO_PHASE": "0",
                "HTMLVIDEO_FRAME_HTML_WARMUP_SECONDS": "0",
                "HTMLVIDEO_FRAME_HTML_STAGGER_SECONDS": "0",
            }, clear=False), \
                 mock.patch.object(frame_html, "run_claude_result", side_effect=fake_claude), \
                 mock.patch.object(frame_html, "build_index_html", return_value=(0, "")), \
                 mock.patch.object(frame_html, "_run_frame_selfcheck", side_effect=sc_results):
                os.environ.pop("HTMLVIDEO_FRAME_HTML_EFFORT", None)
                frame_html.build_frame_html(td, None)

            self.assertEqual(len(seen_envs), 2)
            self.assertNotIn("CLAUDE_CODE_EFFORT_LEVEL", seen_envs[0][1])
            self.assertEqual(seen_envs[1][1].get("CLAUDE_CODE_EFFORT_LEVEL"), "low")

    # ------------------------------------------------------------------
    # Regression 7 (P1-4 & P2-1): dirty-frame verify + contact sheet + sparse WARN
    # ------------------------------------------------------------------
    def test_reg7_dirty_frame_tracking_and_pixels_rebuild_and_sparse_warn(self):
        with tempfile.TemporaryDirectory() as td:
            frames_dir = os.path.join(td, "compositions", "frames")
            snaps_dir = os.path.join(td, "snapshots")
            os.makedirs(frames_dir)
            os.makedirs(snaps_dir)
            with open(os.path.join(td, "index.html"), "w", encoding="utf-8") as f:
                f.write(
                    '<div id="el-f1" data-composition-src="compositions/frames/01-a.html" data-start="0" data-duration="4"></div>\n'
                    '<div id="el-f2" data-composition-src="compositions/frames/02-b.html" data-start="4" data-duration="4"></div>\n'
                    '<div id="el-f3" data-composition-src="compositions/frames/03-c.html" data-start="8" data-duration="4"></div>\n'
                    '<div id="el-captions" data-composition-src="compositions/captions.html" data-start="0" data-duration="12"></div>\n'
                )
            for name in ("01-a.html", "02-b.html", "03-c.html"):
                with open(os.path.join(frames_dir, name), "w", encoding="utf-8") as f:
                    f.write('<template><div id="stage-card" data-stage-layout="top-stepper-center-card"></div></template>')

            before = verify._snapshot_composition_html(td)
            # Modify only frame index 1 (02-b.html)
            with open(os.path.join(frames_dir, "02-b.html"), "w", encoding="utf-8") as f:
                f.write('<template><div id="stage-card" data-stage-layout="top-stepper-center-card">fixed</div></template>')
            after = verify._snapshot_composition_html(td)
            self.assertEqual(verify._compute_dirty_frame_indices(td, before, after), [1])

            # Rollback env disables dirty mode
            with mock.patch.dict(os.environ, {"HTMLVIDEO_VERIFY_DIRTY_SNAPSHOT": "0"}):
                self.assertIsNone(verify._compute_dirty_frame_indices(td, before, after))

            # _run_verify passes --dirty-frames to verify-all.mjs
            fake_proc = mock.Mock(returncode=0, stdout="GATE: PASS\n", stderr="")
            with mock.patch("subprocess.run", return_value=fake_proc) as mrun:
                verify._run_verify(td, logging.getLogger("test"), dirty_frames=[0, 2])
            cmd = mrun.call_args[0][0]
            self.assertIn("--dirty-frames", cmd)
            self.assertEqual(cmd[cmd.index("--dirty-frames") + 1], "0,2")

            # Build 3 synthetic snapshots: frame 0 has a sparse #stage-card (dark border + tiny 10px dot)
            for idx, ts in ((0, "2.0"), (1, "6.0"), (2, "10.0")):
                img = Image.new("RGB", (1920, 1080), (245, 245, 240))
                draw = ImageDraw.Draw(img)
                # Draw #stage-card outer border matching top-stepper-center-card box (0.18..0.82, 0.19..0.65)
                draw.rectangle([346, 205, 1574, 702], outline=(20, 20, 19), width=4)
                if idx == 0:
                    # Sparse interior: ~0.6% active & ~0.5% contrast (< 3.0% / < 0.8%, above empty 0.25% / 0.15%)
                    draw.rectangle([900, 420, 995, 455], fill=(20, 20, 19))
                else:
                    # Rich interior content
                    draw.rectangle([500, 300, 1400, 600], fill=(20, 20, 19))
                img.save(os.path.join(snaps_dir, f"frame-{idx:02d}-at-{ts}s.png"))

            vp = subprocess.run(
                ["python3", "/app/scripts/verify-pixels.py", "--videodir", td, "--rebuild-contact-sheet", "--json"],
                capture_output=True,
                text=True,
            )
            self.assertEqual(vp.returncode, 0, vp.stdout + vp.stderr)
            self.assertTrue(os.path.isfile(os.path.join(snaps_dir, "contact-sheet.jpg")))
            rows = json.loads(vp.stdout)
            f0_findings = rows[0]["findings"]
            self.assertTrue(
                any(sev == "WARN" and "sparse #stage-card interior" in msg for sev, msg in f0_findings),
                f0_findings,
            )
            # Rich frames should not get sparse #stage-card WARN
            for r in rows[1:]:
                self.assertFalse(
                    any("sparse #stage-card interior" in msg for _sev, msg in r["findings"]),
                    r["findings"],
                )

    # ------------------------------------------------------------------
    # Regression 8 (P2-1 blueprint sync + P2-3 infra fixes)
    # ------------------------------------------------------------------
    def test_reg8_blueprint_sync_and_infra_fixes(self):
        bp_src = "/app/skills/hyperframes-animation/blueprints/comparison-split.md"
        bp_dst = "/app/.claude/skills/hyperframes-animation/blueprints/comparison-split.md"
        with open(bp_src, "rb") as f1, open(bp_dst, "rb") as f2:
            b1, b2 = f1.read(), f2.read()
        self.assertEqual(b1, b2)
        self.assertIn(b"top: 42%", b1)
        self.assertIn(b"top 25% header band", b1)

        task_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "videocreate_task.py")
        with open(task_path, encoding="utf-8") as f:
            task_src = f.read()
        self.assertIn("modelname:{modelname} '", task_src)
        self.assertIn("intent_taskid:{intent_taskid} '", task_src)
        self.assertNotIn("step_sync_duration(", task_src)

        with open("/app/html_utility/create_pipeline.py", encoding="utf-8") as f:
            cp_src = f.read()
        self.assertIn("TaskStatus.VIDEO_FRAME_PACKETED", cp_src)
        # Ensure VIDEO_FRAME_PACKETED is reported via async _report_progress, not sync update_task_status
        m_pkt = re.search(r"_report_progress\([\s\S]*?VIDEO_FRAME_PACKETED", cp_src)
        self.assertIsNotNone(m_pkt)

        # QUIC dynamic timeout scaling
        self.assertEqual(quic_http_transport.effective_upload_timeout_sec(1 * 1024 * 1024, 5), 15)
        self.assertEqual(quic_http_transport.effective_upload_timeout_sec(16 * 1024 * 1024, 6), 24)
        self.assertEqual(quic_http_transport.effective_upload_timeout_sec(16 * 1024 * 1024, 120), 120)

        # api-bodies cleanup retention + size cap
        with tempfile.TemporaryDirectory() as td:
            now = time.time()
            old_f = os.path.join(td, "old.json")
            mid_f = os.path.join(td, "mid.json")
            new_f = os.path.join(td, "new.json")
            with open(old_f, "wb") as f:
                f.write(b"x" * 1024)
            with open(mid_f, "wb") as f:
                f.write(b"y" * (700 * 1024))
            with open(new_f, "wb") as f:
                f.write(b"z" * (700 * 1024))
            os.utime(old_f, (now - 10 * 86400, now - 10 * 86400))
            os.utime(mid_f, (now - 2 * 86400, now - 2 * 86400))
            os.utime(new_f, (now - 60, now - 60))

            # Opt-out disables cleanup
            with mock.patch.dict(os.environ, {"HTMLVIDEO_API_BODIES_CLEANUP": "0"}):
                res0 = claude_cli.cleanup_api_bodies(td, max_age_days=7, max_total_mb=1, force=True, now_ts=now)
            self.assertEqual(res0["removed"], 0)
            self.assertTrue(os.path.exists(old_f))

            # Enabled prunes old_f (>7d) and mid_f (to fit <= 1MB) while keeping new_f
            with mock.patch.dict(os.environ, {"HTMLVIDEO_API_BODIES_CLEANUP": "1"}):
                res = claude_cli.cleanup_api_bodies(td, max_age_days=7, max_total_mb=1, force=True, now_ts=now)
            self.assertEqual(res["removed"], 2)
            self.assertEqual(res["remaining"], 1)
            self.assertFalse(os.path.exists(old_f))
            self.assertFalse(os.path.exists(mid_f))
            self.assertTrue(os.path.exists(new_f))


if __name__ == "__main__":
    unittest.main()
