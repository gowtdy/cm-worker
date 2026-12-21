# -*- coding: utf-8 -*-
"""Regression tests for 6b249fe8 visual quality & pacing optimizations."""
from __future__ import annotations

import os
import tempfile
import unittest

from html_utility import frame_html as fh
from html_utility import storyboard_contract as sc
from html_utility import verify as v
from html_utility import visual as vis


class LongVideoPacingScalingTest(unittest.TestCase):
    def test_standard_durations_unchanged_and_long_videos_scale_to_20_frames(self):
        en60 = sc.compute_pacing_budget(60, "en")
        self.assertEqual((en60["min_frames"], en60["max_frames"]), (8, 10))

        en90 = sc.compute_pacing_budget(90, "en")
        self.assertLessEqual(en90["max_frames"], 12)

        en180 = sc.compute_pacing_budget(180, "en")
        self.assertGreaterEqual(en180["min_frames"], 12)
        self.assertLessEqual(en180["max_frames"], 20)

        en300 = sc.compute_pacing_budget(300, "en")
        self.assertEqual((en300["min_frames"], en300["max_frames"]), (18, 20))
        self.assertLessEqual(en300["avg_frame_s"], 17.0)
        # Per-frame cap stays <= 20s equivalent (~47 words at 2.35 wps)
        self.assertLessEqual(en300["per_frame_max"], int(round(20.0 * en300["rate"])))

    def test_format_pacing_budget_block_adds_20s_cap_for_long_video(self):
        brief = "---\nlength: 300s\nlanguage: en\n---\n"
        block = sc.format_pacing_budget_block(brief)
        self.assertIn("18–20 total frames", block)
        self.assertIn("hard cap ≤20s per frame", block)


class AdaptiveHedgeAndHeadingCleanupTest(unittest.TestCase):
    def test_effective_hedge_after_scales_for_long_frames_only(self):
        self.assertEqual(fh._effective_hedge_after(8.5, 80, 100, False), 80)
        self.assertEqual(fh._effective_hedge_after(12.0, 80, 100, False), 80)
        self.assertEqual(fh._effective_hedge_after(18.5, 80, 100, False), 100)
        self.assertEqual(fh._effective_hedge_after(None, 80, 100, False), 80)
        # Explicit env override wins even for long frames
        self.assertEqual(fh._effective_hedge_after(33.2, 60, 100, True), 60)

    def test_frame_duration_seconds_reads_skeleton_or_packet(self):
        d = tempfile.mkdtemp(prefix="fh-dur-")
        frames_dir = os.path.join(d, "compositions", "frames")
        pkts_dir = os.path.join(d, ".hyperframes", "frame-packets")
        os.makedirs(frames_dir, exist_ok=True)
        os.makedirs(pkts_dir, exist_ok=True)

        with open(os.path.join(frames_dir, "05-hill.html"), "w", encoding="utf-8") as f:
            f.write('<template><div id="root" data-duration="32.629"></div></template>')
        self.assertAlmostEqual(fh._frame_duration_seconds(d, "05-hill"), 32.629)

        with open(os.path.join(pkts_dir, "06-spring.md"), "w", encoding="utf-8") as f:
            f.write("## Frame 6\n- duration: 19.28s\n")
        self.assertAlmostEqual(fh._frame_duration_seconds(d, "06-spring"), 19.28)

    def test_strip_dangling_heading_commas(self):
        html = (
            '<template><div id="root">'
            '<h1 class="f8-headline">Fields at the <span class="f8-uw">top<span class="f8-bar"></span></span>,</h1>'
            "<h2>Fast, clean, reliable</h2>"
            "<h2>Standalone title,</h2>"
            "<h2>中文标题，</h2>"
            "<p>Body sentence, stays intact,</p>"
            "</div></template>"
        )
        cleaned, notes = fh._normalize_frame_html(html)
        self.assertIn("heading-trailing-comma-strip=3", notes)
        self.assertIn(
            '<h1 class="f8-headline">Fields at the <span class="f8-uw">top<span class="f8-bar"></span></span></h1>',
            cleaned,
        )
        self.assertIn("<h2>Fast, clean, reliable</h2>", cleaned)
        self.assertIn("<h2>Standalone title</h2>", cleaned)
        self.assertIn("<h2>中文标题</h2>", cleaned)
        self.assertIn("<p>Body sentence, stays intact,</p>", cleaned)


class BlueprintVisualVerifyGuardrailsTest(unittest.TestCase):
    def test_constellation_hub_keepout_and_dual_copy_sync(self):
        a = "/app/skills/hyperframes-animation/blueprints/constellation-hub.md"
        b = "/app/.claude/skills/hyperframes-animation/blueprints/constellation-hub.md"
        with open(a, encoding="utf-8") as fa, open(b, encoding="utf-8") as fb:
            ta, tb = fa.read(), fb.read()
        self.assertEqual(ta, tb)
        self.assertIn("geometry keep-out", ta)
        self.assertIn("72–79cqh", ta)

    def test_visual_prompt_forbids_text_free_css_landscape_collage(self):
        prompt = vis._build_worker_prompt("5", "## Frame 5\n", "## Video direction\n")
        self.assertIn("pure-CSS geometric landscape collage", prompt)
        self.assertIn("editorial diagram", prompt)

    def test_verify_prompt_enforces_visual_balance_top_floor(self):
        prefix = v._fix_prompt_prefix("root", "test")
        self.assertIn("top < 12cqh", prefix)
        self.assertIn("padding-bottom: 17cqh", prefix)


if __name__ == "__main__":
    unittest.main()
