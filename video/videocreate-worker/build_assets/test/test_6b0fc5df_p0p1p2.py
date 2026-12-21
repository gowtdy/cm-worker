"""Targeted Python regression tests for 6b0fc5df P0/P1/P2 fixes."""
import os
import re
import subprocess
import tempfile
import unittest

from html_utility import claude_cli, frame_html, visual


class Test6b0fc5dfFixes(unittest.TestCase):
    def test_p0_1_storyboard_profile_kept_unchanged(self):
        prof = claude_cli._PROFILES["storyboard"]
        self.assertEqual(prof["effort"], "high")
        self.assertEqual(prof["thinking"], "16000")
        self.assertEqual(prof["max_output"], "16000")

    def test_p0_1_htmlvideo_task_passes_voice_to_step_init(self):
        task_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "videocreate_task.py")
        with open(task_path, encoding="utf-8") as f:
            src = f.read()
        m = re.search(r"r\s*=\s*step_init\s*\([\s\S]*?\)", src)
        self.assertIsNotNone(m)
        self.assertIn("voice=", m.group(0))
        self.assertIn("modelcat", m.group(0))
        self.assertIn("modelname", m.group(0))

    def test_p0_3_normalize_strips_container_aria_hidden_keeps_svg(self):
        html = (
            '<template><div id="root">'
            '<div class="clip bg" aria-hidden="true"></div>'
            '<div class="hf-stage-slot" data-skeleton="stage" aria-hidden="true">'
            '<svg class="hf-stage-check" aria-hidden="true"><path/></svg></div>'
            '<div class="f08-ghost-slab" id="f08-slab" aria-hidden="true"><span>old</span></div>'
            '</div></template>'
        )
        cleaned, notes = frame_html._normalize_frame_html(html)
        self.assertIn("container-aria-hidden-strip=1", notes)
        self.assertIn('<div class="f08-ghost-slab" id="f08-slab">', cleaned)
        self.assertIn('<div class="clip bg" aria-hidden="true">', cleaned)
        self.assertIn('<svg class="hf-stage-check" aria-hidden="true">', cleaned)
        self.assertIn('data-skeleton="stage" aria-hidden="true"', cleaned)

    def test_p0_3_normalize_delayed_pulse_ring_co_fixes_and_passes_selfcheck(self):
        html = """<template>
<div id="root" data-composition-id="03-rings" data-width="1080" data-height="1920" data-duration="7.755">
  <div class="clip bg" data-start="0" data-duration="7.755" data-track-index="0"></div>
  <div class="clip hero" data-start="0" data-duration="7.755" data-track-index="1">
    <div class="c3-ring c3-ring-a"></div>
    <div class="c3-ring c3-ring-b"></div>
    <div class="c3-title">Caluma Studio</div>
  </div>
</div>
<style>
#root { position: relative; width: 100cqw; height: 100cqh; overflow: hidden; font-family: "Inter", sans-serif; color: #141413; }
.bg { position: absolute; inset: 0; background: #FAF9F5; }
.hero { position: absolute; inset: 0; }
.c3-ring { position: absolute; left: 50%; top: 50%; border: 1px solid rgba(20,20,19,0.2); border-radius: 50%; }
.c3-ring-a { width: 26cqw; height: 26cqw; }
.c3-ring-b { width: 40cqw; height: 40cqw; }
</style>
<script src="https://cdn.jsdelivr.net/npm/gsap@3.14.2/dist/gsap.min.js"></script>
<script>
const tl = gsap.timeline({ paused: true });
window.__timelines = window.__timelines || {};
window.__timelines["03-rings"] = tl;
tl.set(".c3-ring", { xPercent: -50, yPercent: -50 }, 0);
tl.fromTo(".c3-ring-a", { scale: 0.35, autoAlpha: 0.55 }, { scale: 1.8, autoAlpha: 0, duration: 1.8, ease: "power2.out" }, 0.1);
tl.fromTo(".c3-ring-b", { scale: 0.45, autoAlpha: 0.4 }, { scale: 2.1, autoAlpha: 0, duration: 2.1, ease: "power2.out" }, 0.32);
</script>
</template>"""
        cleaned, notes = frame_html._normalize_frame_html(html)
        self.assertIn("delayed-fromto-imm-false=2", notes)
        self.assertIn("immediateRender: false", cleaned)
        self.assertIn('tl.set(".c3-ring-a", { autoAlpha: 0 }, 0);', cleaned)
        self.assertIn('tl.set(".c3-ring-b", { autoAlpha: 0 }, 0);', cleaned)
        with tempfile.TemporaryDirectory() as td:
            fp = os.path.join(td, "03-rings.html")
            with open(fp, "w", encoding="utf-8") as f:
                f.write(cleaned)
            r = subprocess.run(
                ["node", "/app/scripts/frame-selfcheck.mjs", fp],
                capture_output=True, text=True,
            )
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_p0_3_lock_stage_card_background_strips_secondary_override(self):
        html = """<template>
<div id="root"><div id="stage-card" class="clip hf-stage-card"></div></div>
<style>
#stage-card { position: absolute; width: 88cqw; background: #FAF9F5; border: 1px solid rgba(20,20,19,0.14); }
#stage-card { background: #ECE3D4; gap: 1.6cqh; text-align: center; }
</style>
</template>"""
        cleaned, notes = frame_html._normalize_frame_html(html)
        self.assertIn("stage-card-bg-lock=1", notes)
        self.assertIn("background: #FAF9F5;", cleaned)
        self.assertNotIn("#ECE3D4", cleaned)
        self.assertIn("gap: 1.6cqh; text-align: center;", cleaned)

    def test_p1_stagger_and_hedge_defaults(self):
        self.assertEqual(frame_html.DEFAULT_HEDGE_AFTER, 80)
        self.assertEqual(frame_html.DEFAULT_PREFIX_WARMUP_SECONDS, 4.8)
        self.assertEqual(frame_html.DEFAULT_LAUNCH_STAGGER_SECONDS, 0.45)
        self.assertEqual(visual.DEFAULT_PREFIX_WARMUP_SECONDS, 3.0)
        self.assertEqual(visual.DEFAULT_LAUNCH_STAGGER_SECONDS, 0.35)


if __name__ == "__main__":
    unittest.main()
