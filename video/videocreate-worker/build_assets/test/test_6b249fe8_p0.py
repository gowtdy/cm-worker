# -*- coding: utf-8 -*-
"""Regression tests for 6b249fe8 P0-1, P0-2, and P0-5 (Python side)."""
from __future__ import annotations

import unittest

from html_utility import frame_html as fh
from html_utility import verify as v


class Test6b249fe8P0(unittest.TestCase):
    def test_p01_split_scan_never_spawns_other_worker_alongside_frames(self):
        scan = (
            "── error findings ──\n"
            "  ✗ promoted 14 real canvas_overflow finding(s) from info to error\n"
            "  ✗ [Layout] canvas_overflow in compositions/frames/03-1893.html — div.a — overflow\n"
            "  ✗ [Layout] canvas_overflow in compositions/frames/07-breadth.html — span.b — overflow\n"
            "\n"
            "── actionable summary ──\n"
            "  1) canvas_overflow — Text extends outside (compositions/frames/03-1893.html: div.a; compositions/frames/07-breadth.html: span.b): fix it.\n"
            "\nGATE: FAIL ✗ (2 error finding(s))\n"
        )
        frags, _ = v._split_scan_by_file(scan)
        self.assertNotIn("__other__", frags)
        self.assertEqual(
            set(frags.keys()),
            {
                "compositions/frames/03-1893.html",
                "compositions/frames/07-breadth.html",
            },
        )

    def test_p01_global_only_errors_fall_back_to_single_serial_worker(self):
        scan = (
            "── error findings ──\n"
            "  ✗ exit 1 — transitions mismatch\n"
            "      detail line\n"
            "\n"
            "── actionable summary ──\n"
            "  1) other lint errors — fix index.\n"
            "\nGATE: FAIL ✗ (1 error finding(s))\n"
        )
        frags, _ = v._split_scan_by_file(scan)
        self.assertEqual(frags, {})

    def test_p02_filter_summary_preserves_truncated_rule_only_for_frames_carrying_code(self):
        # Reproduces Round 3 where known-failures `where(..., cap=4)` listed
        # only 03-1893.html + `…+10`, previously wiping canvas_overflow guidance
        # for 07-breadth-of-study.html.
        scan = (
            "── error findings ──\n"
            "  ✗ [Layout] canvas_overflow in compositions/frames/03-1893.html — div.a — overflow\n"
            "  ✗ [Layout] canvas_overflow in compositions/frames/07-breadth-of-study.html — span.kicker — overflow\n"
            "  ✗ [Layout] content_overlap in compositions/frames/09-the-four-words.html — #w1 overlaps #w2 — overlap\n"
            "\n"
            "── actionable summary ──\n"
            "  1) content_overlap — Follow this triage:\n"
            "     - real_collision×1 (compositions/frames/09-the-four-words.html: #w1 overlaps #w2) → reposition.\n"
            "  2) canvas_overflow — Text extends outside (compositions/frames/03-1893.html: div.a; compositions/frames/03-1893.html: span.b; …+10): remove white-space: nowrap and NEVER shrink padding-bottom.\n"
            "\nGATE: FAIL ✗ (3 error finding(s))\n"
        )
        frags, _ = v._split_scan_by_file(scan)
        f7 = frags["compositions/frames/07-breadth-of-study.html"]
        self.assertIn("2) canvas_overflow", f7)
        self.assertIn("remove white-space: nowrap", f7)
        self.assertIn("(see error findings above)", f7)
        # Sibling filenames MUST still never leak into F7's prompt
        self.assertNotIn("03-1893.html", f7)
        self.assertNotIn("09-the-four-words.html", f7)

        # F9 only has content_overlap, NOT canvas_overflow -> canvas_overflow stays dropped
        f9 = frags["compositions/frames/09-the-four-words.html"]
        self.assertIn("1) content_overlap", f9)
        self.assertNotIn("2) canvas_overflow", f9)
        self.assertNotIn("03-1893.html", f9)

    def test_p02_anti_silencing_note_mentions_overflow_and_unconditional_ge2_revert(self):
        note = v._ANTI_SILENCING_REJECTED_NOTE
        self.assertIn("data-layout-allow-overflow", note)
        self.assertIn(">=2", note)
        self.assertIn("ALWAYS reverted", note)

    def test_p05_caption_keepout_invariant_present_in_mechanical_and_visual_prompts(self):
        mech = v._fix_prompt_prefix("Project root: /p\n\n", "scan findings")
        vis = v._build_visual_fix_prompt("VISUAL_GATE: FAIL\nframe-01.png FAIL: empty\n", "/p")
        for prompt in (mech, vis):
            self.assertIn("Caption keep-out invariant", prompt)
            self.assertIn("17cqh", prompt)
            self.assertIn("bottom 17%", prompt)

    def test_p05_normalize_autofixes_f5_fullscreen_overlay_and_skips_from(self):
        # Exact F5 .luojia-tilemac pattern (missing CSS opacity: 0)
        f5_html = """<template>
<div id="root" data-composition-id="05-luojia" data-duration="33.2">
  <div class="clip bg" data-start="0" data-duration="33.2" data-track-index="0"></div>
  <div class="clip stage" data-start="0" data-duration="33.2" data-track-index="1">
    <div class="luojia-tilemac"><div class="luojia-stone"></div></div>
  </div>
</div>
<style>
  #root { position: relative; width: 100cqw; height: 100cqh; overflow: hidden; }
  #root .bg { background-color: #FAF9F5; }
  .luojia-tilemac {
    position: absolute;
    inset: 0;
    margin: auto;
    background-color: #CC785C;
  }
</style>
<script>
const tl = gsap.timeline({ paused: true });
const tilemac = document.querySelector(".luojia-tilemac");
tl.set(tilemac, { autoAlpha: 1, "--dof": "0px" }, 0);
tl.to(tilemac, { autoAlpha: 0, duration: 1.4 }, 9.8);
</script>
</template>"""
        cleaned, notes = fh._normalize_frame_html(f5_html)
        self.assertIn("fullscreen-overlay-initial-hide=1", notes)
        self.assertIn("opacity: 0;", cleaned)
        # Idempotent on second pass
        cleaned2, notes2 = fh._normalize_frame_html(cleaned)
        self.assertEqual(cleaned2, cleaned)
        self.assertEqual(notes2, [])

        # `.from()` overlay MUST NOT have CSS opacity: 0 auto-injected (would tween 0 -> 0)
        from_html = """<template>
<div id="root" data-composition-id="05-from" data-duration="10">
  <div class="cover-panel"></div>
</div>
<style>
  .cover-panel {
    position: absolute;
    inset: 0;
    background-color: #141413;
  }
</style>
<script>
const tl = gsap.timeline({ paused: true });
tl.from(".cover-panel", { opacity: 0, duration: 0.5 }, 2.0);
</script>
</template>"""
        cleaned_from, notes_from = fh._normalize_frame_html(from_html)
        self.assertEqual(notes_from, [])
        self.assertEqual(cleaned_from, from_html)
        self.assertNotIn("opacity: 0;", cleaned_from)


if __name__ == "__main__":
    unittest.main()
