# -*- coding: utf-8 -*-
"""Unit tests for html_utility.verify (scan precheck + digest guard messaging)."""
from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

from html_utility import verify as v
from html_utility import verify_overlap_autofix as ao


class ScanUnactionableTest(unittest.TestCase):
    def test_fail_zero_errors_no_numbered_action(self):
        out = """
── actionable summary ──
  #2 tell only — digit-led ids exist but no digit-led selectors. No action.

GATE: FAIL ✗ (lint ok=True, check exit=1, digit-led selectors=0, missing frames=0, transitions=ok, 0 error finding(s))
"""
        self.assertTrue(v.scan_looks_unactionable(out))

    def test_fail_with_numbered_action_is_actionable(self):
        out = """
── actionable summary ──
  1) Known failure #4 candidate — content_overlap: add data-layout-allow-overlap

GATE: FAIL ✗ (…, 8 error finding(s))
"""
        self.assertFalse(v.scan_looks_unactionable(out))

    def test_pass_is_not_unactionable(self):
        self.assertFalse(
            v.scan_looks_unactionable("GATE: PASS ✓ (lint+check+structural+transitions)")
        )

    def test_parser_infra_marker(self):
        out = "  ✗ PARSER/INFRA: check exited non-zero but 0 error findings\nGATE: FAIL ✗"
        self.assertTrue(v.scan_looks_unactionable(out))


def _visual_scan(with_payload: bool = False) -> str:
    """Mechanical PASS teed above a pixels FAIL. Payload is a trap for auto-overlap."""
    body = (
        "══ verify-all [verify] ══\n"
        "── mechanical gate (verify-report) ──\n"
        "GATE: PASS ✓ (lint+check+structural+transitions)\n"
        "── actionable summary ──\n"
        "  No action. See known-failures.mjs\n"
        "── visual gate (snapshot + pixels) ──\n"
        "frame-03.png                         FAIL: collapse: narrow blob in corner\n"
        "frame-05.png                         FAIL: empty frame (0.01% content)\n"
        "SUMMARY: 2 snapshot(s), 2 FAIL finding(s)\n"
        "\nverify-all: MECHANICAL PASS / VISUAL FAIL (pixels)\n"
        "VISUAL_GATE: FAIL\n"
    )
    if with_payload:
        body += _payload_line(_ROWS_SAMPLE) + "\n"
    return body


def _mechanical_scan() -> str:
    return (
        "── actionable summary ──\n"
        "  1) Known failure #4 candidate — content_overlap\n\n"
        "GATE: FAIL ✗ (…, 2 error finding(s))\n"
        "verify-all: mechanical gate FAIL (report exit 1) — visual gate not opened.\n"
    )


class ScanFailureKindTest(unittest.TestCase):
    def test_gate_fail_without_visual_marker_is_mechanical(self):
        out = _mechanical_scan()
        self.assertNotIn("VISUAL_GATE:", out)
        self.assertEqual(v.classify_scan_failure(out), "mechanical")
        self.assertEqual(v.classify_scan_failure(_scan([])), "mechanical")

    def test_visual_gate_fail_is_visual_even_after_gate_pass(self):
        out = _visual_scan()
        self.assertEqual(v.classify_scan_failure(out), "visual")
        self.assertFalse(v.scan_looks_unactionable(out))

    def test_visual_gate_pass_is_not_a_failure_kind(self):
        self.assertIsNone(
            v.classify_scan_failure("GATE: PASS ✓\nVISUAL_GATE: PASS\n")
        )


class FixPlaybookTest(unittest.TestCase):
    def test_playbook_delegates_to_catalog_single_source(self):
        pb = v._FIX_PLAYBOOK
        self.assertIn("known-failures.mjs", pb)
        # Per-failure rules moved out of the playbook into the catalog; the
        # playbook must not keep a second copy (that drift was the bug).
        self.assertNotIn("designed_overlay", pb)
        self.assertNotIn("real_collision", pb)
        self.assertNotIn("ambiguous", pb)
        self.assertNotIn("data-layout-allow-overlap", pb)

    def test_partial_miss_marker_is_unactionable(self):
        out = (
            "  ✗ PARSER/INFRA: check JSON declares errorCount that parsed findings "
            "do not match — declared=8 parsed=1\n"
            "── actionable summary ──\n"
            "  1) Known failure #4 — content_overlap triage — designed_overlay×1\n"
            "GATE: FAIL ✗ (…, 1 error finding(s))\n"
        )
        self.assertTrue(v.scan_looks_unactionable(out))


class VerifyFramePrecheckTest(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(prefix="verify-pre-")
        os.makedirs(os.path.join(self.d, "compositions", "frames"), exist_ok=True)
        for name in ("hyperframes.json", "index.html", "STORYBOARD.md"):
            with open(os.path.join(self.d, name), "w") as f:
                f.write("x\n")
        with open(
            os.path.join(self.d, "compositions", "frames", "01-hook.html"), "w"
        ) as f:
            f.write("<template></template>")
        self.logger = logging.getLogger("test.verify")
        p = mock.patch.object(v, "_run_prepare", return_value=(0, "verify-all: prepare done ✓\n"))
        self.prep = p.start(); self.addCleanup(p.stop)

    def test_unactionable_scan_raises_without_claude(self):
        scan = (
            "── actionable summary ──\n"
            "  #2 tell only. No action.\n\n"
            "GATE: FAIL ✗ (…, 0 error finding(s))\n"
        )
        with mock.patch.object(v, "_run_verify", return_value=(1, scan)), \
             mock.patch.object(v, "_run_fix_worker") as claude:
            with self.assertRaises(RuntimeError) as ctx:
                v.verify_frame(self.d, self.logger)
        claude.assert_not_called()
        self.assertIn("0 actionable findings", str(ctx.exception))
        self.assertIn("refusing to invoke the model", str(ctx.exception))

    def test_actionable_scan_invokes_claude(self):
        scan = (
            "── actionable summary ──\n"
            "  1) Known failure #4 candidate — content_overlap\n\n"
            "GATE: FAIL ✗ (…, 2 error finding(s))\n"
        )
        with mock.patch.object(v, "_run_verify", side_effect=[
                 (1, scan),
                 (0, "GATE: PASS ✓\n"),
             ]), \
             mock.patch.object(v, "_run_fix_worker", return_value=0) as claude, \
             mock.patch.object(v, "_composition_html_digest", side_effect=["a", "b"]), \
             mock.patch.object(
                 v, "_validate_verify_outputs",
                 return_value=os.path.join(self.d, "snapshots", "contact-sheet.jpg"),
             ):
            # need a fake contact sheet path existence? validate is mocked
            out = v.verify_frame(self.d, self.logger)
        claude.assert_called_once()
        self.assertIn("contact-sheet", out)


_FRAME_05 = """<template>
<div id="root" data-composition-id="05-price" data-duration="5">
  <div class="clip f5-bg" data-start="0" data-duration="5">
    <div class="price-num">&#8212;</div>
    <div class="price-tag">Price You Pay</div>
    <div class="f5-stamp">FAIR</div>
    <div class="cap-sub">A great company</div>
    <img src="x.png" class="seal" />
  </div>
  <script>document.querySelector("div.price-num > span:nth-of-type(1)")</script>
</div>
</template>
"""

_FRAME_08 = """<template>
<div id="root" data-composition-id="08-stock">
  <div class="clip f8-bg" data-start="0">
    <div class="f8-ticker">
      <span>BUY TEST</span><span class="f8-dot">·</span>
      <span>SELL RULES</span><span class="f8-dot">·</span>
      <span>EXIT RULES</span>
    </div>
    <div class="f8-ticker f8-ticker-b" data-layout-allow-overlap="true"><span>X</span></div>
  </div>
</div>
</template>
"""


def _payload_line(rows: list[dict], **extra) -> str:
    body = {"version": 1, "designed_overlay": rows, "real_collision": [],
            "ambiguous": [], "other_check_errors": 0}
    body.update(extra)
    return ao.FINDINGS_JSON_PREFIX + json.dumps(body)


def _scan(rows: list[dict], actionable: str = "", **extra) -> str:
    return (
        "══ verify-all [verify] ══\n"
        "── structural gate ──\n"
        "  ✓ frame-selfcheck: 7/7 PASS\n"
        "── check ──\n"
        "  ✗ [Layout] content_overlap in compositions/frames/05-price.html — "
        "div.price-num inside div.price-tag\n"
        "  ⚠ [Contrast] contrast_aa_failure in compositions/frames/01.html — x\n"
        "── frame midpoints ──\n  AT: 1,2,3\n\n"
        "── actionable summary ──\n"
        + (actionable or "  1) Known failure #4 — content_overlap triage — designed_overlay×1\n")
        + "\nGATE: FAIL ✗ (lint ok=true, check exit=1, 1 error finding(s))\n"
        + _payload_line(rows, **extra) + "\n"
        "\nverify-all: report exit 1 — fix the findings above, then rerun the verify phase (prepare already ran).\n"
    )


def _safe(row: dict, token: str = "x", side: str = "selector") -> dict:
    return {**row, "reason": f'decorative token "{token}"', "autofix_ok": True,
            "mark_side": side}


def _weak(row: dict, token: str) -> dict:
    return {**row, "reason": f'weak decorative token "{token}"', "autofix_ok": False,
            "mark_side": None}


# Rows as findingsPayload emits them for the 6b02 shapes: strong tokens are
# auto-fixable on their own side; weak ones (tag / dot) stay with the model.
_ROWS_SAMPLE = [
    _safe({"file": "compositions/frames/05-price.html", "selector": "div.price-num",
           "container": "div.f5-stamp"}, "stamp", side="container"),
    _safe({"file": "compositions/frames/08-stock.html",
           "selector": "div.f8-ticker > span:nth-of-type(3)",
           "container": "span.f8-row-text"}, "ticker"),
    _weak({"file": "compositions/frames/05-price.html", "selector": "div.price-num",
           "container": "div.price-tag"}, "tag"),
    _weak({"file": "compositions/frames/08-stock.html", "selector": "span.f8-dot",
           "container": "span.f8-row-text"}, "dot"),
]

_VERIFY_CHECK_PARSE = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "scripts", "lib", "verify-check-parse.mjs",
)


def _js_findings_payload(errors: list[dict]) -> dict:
    """Run the real JS triage (``findingsPayload``) on CLI-shaped errors."""
    script = (
        f"import {{ findingsPayload }} from {json.dumps(_VERIFY_CHECK_PARSE)};"
        "const errs = JSON.parse(process.argv[1]);"
        "process.stdout.write(JSON.stringify(findingsPayload(errs)));"
    )
    proc = subprocess.run(
        ["node", "--input-type=module", "-e", script, json.dumps(errors)],
        capture_output=True, text=True, timeout=30, check=True,
    )
    return json.loads(proc.stdout)


class _ProjectMixin:
    def _make_project(self) -> str:
        d = tempfile.mkdtemp(prefix="verify-ao-")
        frames = os.path.join(d, "compositions", "frames")
        os.makedirs(frames)
        for name in ("hyperframes.json", "index.html", "STORYBOARD.md"):
            with open(os.path.join(d, name), "w") as f:
                f.write("x\n")
        for name, body in (("05-price.html", _FRAME_05), ("08-stock.html", _FRAME_08)):
            with open(os.path.join(frames, name), "w", encoding="utf-8") as f:
                f.write(body)
        return d

    def _read(self, d: str, name: str) -> str:
        with open(os.path.join(d, "compositions", "frames", name), encoding="utf-8") as f:
            return f.read()


class SelectorParseTest(unittest.TestCase):
    def test_compound_forms(self):
        c = ao.parse_selector("div.price-num")
        self.assertEqual((c[0].tag, c[0].classes), ("div", ["price-num"]))
        c = ao.parse_selector("#\\30 7-hero")
        self.assertEqual(c[0].id, "07-hero")
        c = ao.parse_selector('div[data-layout-name="card"]')
        self.assertEqual(c[0].attrs, {"data-layout-name": "card"})
        c = ao.parse_selector('[data-layout-name="hero card"]')
        self.assertEqual(c[0].attrs, {"data-layout-name": "hero card"})
        c = ao.parse_selector("div.f8-ticker > span:nth-of-type(5)")
        self.assertEqual(len(c), 2)
        self.assertEqual(c[1].nth_of_type, 5)
        self.assertFalse(c[1].anchorable)

    def test_unsupported_forms(self):
        for sel in ("", "div p", "a, b", "div:hover", "div > "):
            self.assertIsNone(ao.parse_selector(sel), sel)


class OverlapAutofixUnitTest(unittest.TestCase, _ProjectMixin):
    def setUp(self):
        self.logger = logging.getLogger("test.verify.ao")

    def test_marks_sample_targets(self):
        d = self._make_project()
        res = ao.autofix_designed_overlays(d, _scan(_ROWS_SAMPLE), self.logger)
        self.assertTrue(res.changed)
        self.assertEqual(res.handled, 2)
        self.assertEqual(len(res.unresolved), 2)  # weak tag / dot rows
        f5 = self._read(d, "05-price.html")
        self.assertIn('<div class="f5-stamp" data-layout-allow-overlap="true">', f5)
        self.assertIn('<div class="price-num">', f5)
        self.assertIn('<div class="price-tag">', f5)
        self.assertIn('<div class="cap-sub">', f5)
        self.assertIn('querySelector("div.price-num > span:nth-of-type(1)")', f5)
        f8 = self._read(d, "08-stock.html")
        self.assertIn('<div class="f8-ticker" data-layout-allow-overlap="true">', f8)
        # f8-dot is a weak row, but sits under the flagged .f8-ticker anyway
        self.assertIn('<span class="f8-dot">·</span>', f8)
        self.assertEqual(f8.count("data-layout-allow-overlap"), 2)
        self.assertEqual(res.nodes_marked, 2)

    def test_only_autofix_ok_rows_are_written(self):
        d = self._make_project()
        base = {"file": "compositions/frames/05-price.html", "selector": "div.price-num",
                "container": "div.price-tag", "mark_side": "selector"}
        rows = [
            {**base, "reason": "fixHint says intentional"},
            {**base, "reason": 'decorative token "x"', "autofix_ok": False},
            {**base, "reason": 'decorative token "x"', "autofix_ok": "true"},
            # Legacy rows without autofix_ok: a "safe-looking" reason no longer qualifies
            {**base, "reason": "dataAttributes mark it intentional"},
            {**base, "reason": 'decorative token "tag"'},
        ]
        before = self._read(d, "05-price.html")
        with self.assertLogs("test.verify.ao", level="INFO") as logs:
            res = ao.autofix_designed_overlays(d, _scan(rows), self.logger)
        self.assertFalse(res.changed)
        self.assertEqual(len(res.unresolved), 5)
        self.assertEqual(before, self._read(d, "05-price.html"))
        self.assertTrue(any("left for the model" in m for m in logs.output))

    def test_missing_mark_side_is_skipped(self):
        d = self._make_project()
        base = {"file": "compositions/frames/05-price.html", "selector": "div.price-num",
                "container": "div.f5-stamp", "reason": 'decorative token "stamp"',
                "autofix_ok": True}
        before = self._read(d, "05-price.html")
        with self.assertLogs("test.verify.ao", level="INFO") as logs:
            res = ao.autofix_designed_overlays(
                d, _scan([dict(base), {**base, "mark_side": "both"}]), self.logger)
        self.assertFalse(res.changed)
        self.assertEqual(len(res.unresolved), 2)
        self.assertEqual(before, self._read(d, "05-price.html"))
        self.assertTrue(any("mark_side=None" in m for m in logs.output))

    def test_mark_side_container_marks_only_container(self):
        d = self._make_project()
        row = _safe({"file": "compositions/frames/05-price.html",
                     "selector": "div.price-num", "container": "div.f5-stamp"},
                    "stamp", side="container")
        res = ao.autofix_designed_overlays(d, _scan([row]), self.logger)
        self.assertEqual(res.nodes_marked, 1)
        f5 = self._read(d, "05-price.html")
        self.assertIn('<div class="f5-stamp" data-layout-allow-overlap="true">', f5)
        self.assertIn('<div class="price-num">', f5)
        self.assertEqual(f5.count("data-layout-allow-overlap"), 1)

    def test_mark_side_not_found_does_not_fall_back(self):
        d = self._make_project()
        rows = [
            _safe({"file": "compositions/frames/05-price.html",
                   "selector": "#runtime-only", "container": "div.f5-stamp"}, "stamp"),
            _safe({"file": "compositions/frames/05-price.html",
                   "selector": "div.f5-stamp", "container": "div.nope"},
                  "stamp", side="container"),
            _safe({"file": "compositions/frames/05-price.html",
                   "selector": "div.f5-stamp", "container": ""}, side="container"),
        ]
        before = self._read(d, "05-price.html")
        res = ao.autofix_designed_overlays(d, _scan(rows), self.logger)
        self.assertFalse(res.changed)
        self.assertEqual(len(res.unresolved), 3)
        self.assertIn("mark_side=selector #runtime-only", res.unresolved[0])
        self.assertIn("mark_side=container has no selector", res.unresolved[2])
        self.assertEqual(before, self._read(d, "05-price.html"))

    @unittest.skipUnless(shutil.which("node"), "node not installed")
    def test_js_triage_never_autofixes_caption_or_weak_tags(self):
        """End to end through the real JS triage: caption band and weak tokens
        must not be written; the strong ticker row still is."""
        d = self._make_project()
        f5, f8 = "compositions/frames/05-price.html", "compositions/frames/08-stock.html"
        errors = [
            {"code": "content_overlap", "file": f5, "selector": "div.cap-sub",
             "container": "#caption-word-32-0", "msg": ""},
            {"code": "content_overlap", "file": f5, "selector": "#caption-word-32-0",
             "container": "div.cap-sub", "msg": ""},
            {"code": "content_overlap", "file": f5, "selector": "div.f5-cap-pill",
             "container": "#caption-word-3-1", "msg": ""},
            {"code": "content_overlap", "file": f5, "selector": "div.price-num",
             "container": "div.price-tag", "msg": ""},
            {"code": "content_overlap", "file": f8, "selector": "span.f8-dot",
             "container": "div.f8-ticker", "msg": ""},
        ]
        payload = _js_findings_payload(errors)
        self.assertEqual(len(payload["real_collision"]), 3)
        line = ao.FINDINGS_JSON_PREFIX + json.dumps(payload)
        before = self._read(d, "05-price.html"), self._read(d, "08-stock.html")
        res = ao.autofix_designed_overlays(d, f"GATE: FAIL ✗\n{line}\n", self.logger)
        self.assertFalse(res.changed)
        self.assertEqual(before, (self._read(d, "05-price.html"), self._read(d, "08-stock.html")))
        self.assertNotIn('class="cap-sub" data-layout-allow-overlap', self._read(d, "05-price.html"))
        ticker = _js_findings_payload([{
            "code": "content_overlap", "file": f8,
            "selector": "div.f8-ticker > span:nth-of-type(3)",
            "container": "span.f8-row-text", "msg": ""}])
        line = ao.FINDINGS_JSON_PREFIX + json.dumps(ticker)
        res = ao.autofix_designed_overlays(d, f"GATE: FAIL ✗\n{line}\n", self.logger)
        self.assertEqual(res.nodes_marked, 1)
        self.assertIn('<div class="f8-ticker" data-layout-allow-overlap="true">',
                      self._read(d, "08-stock.html"))

    def test_ambiguous_and_real_rows_never_written(self):
        d = self._make_project()
        row = _safe({"file": "compositions/frames/05-price.html",
                     "selector": "div.cap-sub", "container": ""})
        before = self._read(d, "05-price.html")
        res = ao.autofix_designed_overlays(
            d, _scan([], ambiguous=[row], real_collision=[row]), self.logger)
        self.assertFalse(res.changed)
        self.assertEqual(before, self._read(d, "05-price.html"))

    def test_payload_version_mismatch_skips(self):
        d = self._make_project()
        before = self._read(d, "05-price.html")
        with self.assertLogs("test.verify.ao", level="WARNING") as logs:
            res = ao.autofix_designed_overlays(d, _scan(_ROWS_SAMPLE, version=2), self.logger)
        self.assertFalse(res.changed)
        self.assertEqual(before, self._read(d, "05-price.html"))
        self.assertTrue(any("version" in m for m in logs.output))

    def _write_frame(self, d: str, name: str, body: str, newline: str = "\n") -> str:
        path = os.path.join(d, "compositions", "frames", name)
        with open(path, "w", encoding="utf-8", newline=newline) as f:
            f.write(body)
        return path

    def test_anchor_deeper_than_parent_is_unresolved(self):
        d = self._make_project()
        self._write_frame(d, "09-deep.html", (
            '<template><div id="root" data-composition-id="09">\n'
            '<div class="wrap"><div>a</div><div><span>x</span></div></div>\n'
            '<div class="row"><span>y</span><span>z</span></div>\n'
            '</div></template>\n'))
        rows = [
            _safe({"file": "compositions/frames/09-deep.html",
                   "selector": "div.wrap > div:nth-of-type(2) > span:nth-of-type(1)",
                   "container": ""}),
        ]
        with self.assertLogs("test.verify.ao", level="INFO") as logs:
            res = ao.autofix_designed_overlays(d, _scan(rows), self.logger)
        self.assertFalse(res.changed)
        self.assertEqual(len(res.unresolved), 1)
        self.assertIn("more than one level above", res.unresolved[0])
        self.assertTrue(any("unresolved" in m for m in logs.output))
        # One hook-less child segment → the direct parent is marked
        rows = [_safe({"file": "compositions/frames/09-deep.html",
                       "selector": "div.row > span:nth-of-type(2)", "container": ""})]
        res = ao.autofix_designed_overlays(d, _scan(rows), self.logger)
        self.assertEqual(res.nodes_marked, 1)
        self.assertIn('<div class="row" data-layout-allow-overlap="true">',
                      self._read(d, "09-deep.html"))
        # Parent without a matching child segment is not a target
        rows = [_safe({"file": "compositions/frames/09-deep.html",
                       "selector": "div.row > span:nth-of-type(7)", "container": ""})]
        res = ao.autofix_designed_overlays(d, _scan(rows), self.logger)
        self.assertFalse(res.changed)

    def test_too_many_matches_left_for_model(self):
        d = self._make_project()
        spans = "".join(f'<span class="sticker">{i}</span>' for i in range(4))
        self._write_frame(d, "10-many.html", (
            '<template><div id="root" data-composition-id="10">'
            f'<div class="a">{spans}</div>'
            f'<div class="b" data-layout-allow-overlap="true">{spans}</div>'
            '</div></template>'))
        rows = [_safe({"file": "compositions/frames/10-many.html",
                       "selector": "span.sticker", "container": ""})]
        before = self._read(d, "10-many.html")
        with self.assertLogs("test.verify.ao", level="WARNING") as logs:
            res = ao.autofix_designed_overlays(d, _scan(rows), self.logger)
        self.assertFalse(res.changed)
        self.assertEqual(before, self._read(d, "10-many.html"))
        self.assertTrue(any("too broad" in m for m in logs.output))
        # Nodes already covered by a flagged ancestor do not count
        self._write_frame(d, "10-many.html", (
            '<template><div id="root" data-composition-id="10">'
            '<div class="a"><span class="sticker">0</span></div>'
            f'<div class="b" data-layout-allow-overlap="true">{spans}</div>'
            '</div></template>'))
        res = ao.autofix_designed_overlays(d, _scan(rows), self.logger)
        self.assertEqual(res.nodes_marked, 1)

    def test_broad_row_covered_by_same_batch_parent(self):
        d = self._make_project()
        seals = "".join('<span>w</span><span class="f8-seal">·</span>' for _ in range(5))
        self._write_frame(d, "08-stock.html", (
            '<template><div id="root" data-composition-id="08">'
            f'<div class="f8-ticker">{seals}</div></div></template>'))
        dot = _safe({"file": "compositions/frames/08-stock.html",
                     "selector": "span.f8-seal", "container": ""}, "seal")
        ticker = _safe({"file": "compositions/frames/08-stock.html",
                        "selector": "div.f8-ticker > span:nth-of-type(3)", "container": ""})
        res = ao.autofix_designed_overlays(d, _scan([dot, ticker]), self.logger)
        self.assertEqual(res.unresolved, [])
        self.assertEqual(res.nodes_marked, 1)
        f8 = self._read(d, "08-stock.html")
        self.assertIn('<div class="f8-ticker" data-layout-allow-overlap="true">', f8)
        self.assertEqual(f8.count("data-layout-allow-overlap"), 1)

    def test_crlf_and_mode_preserved(self):
        d = self._make_project()
        path = self._write_frame(
            d, "05-price.html", _FRAME_05.replace("\n", "\r\n"), newline="")
        os.chmod(path, 0o644)
        ao.autofix_designed_overlays(d, _scan(_ROWS_SAMPLE[:1]), self.logger)
        with open(path, "rb") as f:
            raw = f.read()
        self.assertIn(b'<div class="f5-stamp" data-layout-allow-overlap="true">', raw)
        self.assertEqual(raw.count(b"\r\n"), _FRAME_05.count("\n"))
        self.assertNotIn(b"\r\r", raw)
        self.assertEqual(os.stat(path).st_mode & 0o777, 0o644)
        frames = os.listdir(os.path.dirname(path))
        self.assertFalse([n for n in frames if n.endswith(".tmp")])

    def test_idempotent(self):
        d = self._make_project()
        ao.autofix_designed_overlays(d, _scan(_ROWS_SAMPLE), self.logger)
        snap = self._read(d, "05-price.html"), self._read(d, "08-stock.html")
        res = ao.autofix_designed_overlays(d, _scan(_ROWS_SAMPLE), self.logger)
        self.assertFalse(res.changed)
        self.assertEqual(snap, (self._read(d, "05-price.html"), self._read(d, "08-stock.html")))

    def test_self_closing(self):
        d = self._make_project()
        rows = [_safe({"file": "compositions/frames/05-price.html", "selector": "img.seal",
                       "container": "div.price-num"}, "seal")]
        res = ao.autofix_designed_overlays(d, _scan(rows), self.logger)
        self.assertEqual(res.handled, 1)
        f5 = self._read(d, "05-price.html")
        self.assertIn('<img src="x.png" class="seal" data-layout-allow-overlap="true" />', f5)
        self.assertIn('<div class="price-num">', f5)

    def test_refuses_root_clip_bare_and_outside_paths(self):
        d = self._make_project()
        rows = [_safe(r) for r in (
            {"file": "compositions/frames/05-price.html", "selector": "#root",
             "container": ""},
            {"file": "compositions/frames/05-price.html",
             "selector": 'div[data-start="0"]', "container": ""},
            {"file": "compositions/frames/05-price.html",
             "selector": "div > div:nth-of-type(2)", "container": ""},
            {"file": "compositions/frames/05-price.html", "selector": "div.nope",
             "container": ""},
            {"file": "../outside.html", "selector": "div.x", "container": ""},
            {"file": "index.html", "selector": "div.x", "container": ""},
        )]
        before = self._read(d, "05-price.html")
        res = ao.autofix_designed_overlays(d, _scan(rows), self.logger)
        self.assertFalse(res.changed)
        self.assertEqual(len(res.unresolved), 6)
        self.assertEqual(before, self._read(d, "05-price.html"))

    def test_no_payload_is_noop(self):
        d = self._make_project()
        res = ao.autofix_designed_overlays(d, "GATE: FAIL ✗\n", self.logger)
        self.assertFalse(res.changed)
        self.assertIsNone(ao.parse_findings_payload("VERIFY_FINDINGS_JSON {bad"))

    def test_caption_keepout_deletes_strip(self):
        d = self._make_project()
        row = {"file": "compositions/frames/05-price.html",
               "selector": "div.cap-sub", "container": "#caption-word-32-0"}
        res = ao.autofix_caption_keepout(d, _scan([], real_collision=[row]), self.logger)
        self.assertTrue(res.changed)
        self.assertEqual(res.handled, 1)
        f5 = self._read(d, "05-price.html")
        self.assertNotIn("cap-sub", f5)
        # The overlapping frame caption strip is gone; siblings survive.
        self.assertIn('<div class="price-tag">', f5)
        self.assertIn('<div class="f5-stamp">', f5)

    def test_caption_keepout_ignores_non_caption_row(self):
        d = self._make_project()
        row = {"file": "compositions/frames/05-price.html",
               "selector": "div.price-num", "container": "div.price-tag"}
        before = self._read(d, "05-price.html")
        res = ao.autofix_caption_keepout(d, _scan([], real_collision=[row]), self.logger)
        self.assertFalse(res.changed)
        self.assertEqual(before, self._read(d, "05-price.html"))


class VerifyFrameAutoOverlapTest(unittest.TestCase, _ProjectMixin):
    def setUp(self):
        self.d = self._make_project()
        self.logger = logging.getLogger("test.verify.flow")
        self.sheet = os.path.join(self.d, "snapshots", "contact-sheet.jpg")
        p = mock.patch.object(v, "_run_prepare", return_value=(0, "verify-all: prepare done ✓\n"))
        self.prep = p.start(); self.addCleanup(p.stop)

    def _run(self, scans, env=None, claude_rc=0):
        env = env or {}
        with mock.patch.dict(os.environ, env, clear=False), \
             mock.patch.object(v, "_run_verify", side_effect=scans) as scan, \
             mock.patch.object(v, "_run_fix_worker", return_value=claude_rc) as claude, \
             mock.patch.object(v, "_validate_verify_outputs", return_value=self.sheet):
            if "HTMLVIDEO_VERIFY_AUTO_OVERLAP" not in env:
                os.environ.pop("HTMLVIDEO_VERIFY_AUTO_OVERLAP", None)
            out = v.verify_frame(self.d, self.logger)
        return out, scan, claude

    def test_designed_overlay_only_skips_claude(self):
        out, scan, claude = self._run([(1, _scan(_ROWS_SAMPLE)), (0, "GATE: PASS ✓\n")])
        self.assertEqual(out, self.sheet)
        claude.assert_not_called()
        self.assertEqual(scan.call_count, 2)
        self.assertIn('data-layout-allow-overlap="true"', self._read(self.d, "05-price.html"))

    def test_clean_first_scan_is_untouched(self):
        before = self._read(self.d, "05-price.html")
        out, scan, claude = self._run([(0, "GATE: PASS ✓\n")])
        self.assertEqual(scan.call_count, 1)
        claude.assert_not_called()
        self.assertEqual(before, self._read(self.d, "05-price.html"))

    def test_auto_overlap_disabled_uses_model(self):
        def fake_claude(project_dir, prompt, logger, skill):
            path = os.path.join(project_dir, "compositions", "frames", "08-stock.html")
            with open(path, "a") as f:
                f.write("<!-- edited -->\n")
            return 0

        with mock.patch.dict(os.environ, {"HTMLVIDEO_VERIFY_AUTO_OVERLAP": "0"}), \
             mock.patch.object(v, "_run_verify",
                               side_effect=[(1, _scan(_ROWS_SAMPLE)), (0, "GATE: PASS ✓\n")]), \
             mock.patch.object(v, "_run_fix_worker", side_effect=fake_claude) as claude, \
             mock.patch.object(v, "_validate_verify_outputs", return_value=self.sheet):
            v.verify_frame(self.d, self.logger)
        claude.assert_called_once()
        self.assertNotIn("data-layout-allow-overlap=\"true\"",
                         self._read(self.d, "05-price.html"))

    def test_remaining_real_collision_goes_to_model_with_rescan_output(self):
        remaining = _scan(
            [], actionable="  1) Known failure #4 — content_overlap triage — "
            "real_collision×1 (x): reposition\n",
            real_collision=[{"file": "compositions/frames/05-price.html",
                             "selector": "h1.title", "container": "p.body"}],
        )
        prompts = []

        def fake_claude(project_dir, prompt, logger, skill):
            prompts.append(prompt)
            with open(os.path.join(project_dir, "compositions", "frames",
                                   "05-price.html"), "a") as f:
                f.write("<!-- moved -->\n")
            return 0

        with mock.patch.dict(os.environ, {}, clear=False), \
             mock.patch.object(v, "_run_verify", side_effect=[
                 (1, _scan(_ROWS_SAMPLE)), (1, remaining), (0, "GATE: PASS ✓\n")]), \
             mock.patch.object(v, "_run_fix_worker", side_effect=fake_claude), \
             mock.patch.object(v, "_validate_verify_outputs", return_value=self.sheet):
            os.environ.pop("HTMLVIDEO_VERIFY_AUTO_OVERLAP", None)
            v.verify_frame(self.d, self.logger)
        self.assertEqual(len(prompts), 1)
        self.assertIn("real_collision×1", prompts[0])
        self.assertNotIn("designed_overlay×1", prompts[0])

    def test_autofix_crash_returns_original_scan(self):
        scan = _scan(_ROWS_SAMPLE)
        with mock.patch.object(v, "autofix_designed_overlays",
                               side_effect=RuntimeError("boom")), \
             mock.patch.object(v, "_run_verify") as rescan, \
             self.assertLogs("test.verify.flow", level="ERROR") as logs:
            out = v._auto_fix_overlaps(self.d, 1, scan, 1, self.logger)
        self.assertEqual(out, (1, scan))
        rescan.assert_not_called()
        self.assertTrue(any("crashed" in m for m in logs.output))

    def _edit_claude(self, project_dir, prompt, logger, skill):
        with open(os.path.join(project_dir, "compositions", "frames",
                               "05-price.html"), "a") as f:
            f.write("<!-- moved -->\n")
        return 0

    def test_final_rescan_gets_autofix_pass(self):
        remaining = _scan([], real_collision=[{
            "file": "compositions/frames/05-price.html",
            "selector": "h1.title", "container": "p.body"}])
        with mock.patch.dict(os.environ, {"HTMLVIDEO_VERIFY_FIX_ROUNDS": "1"}), \
             mock.patch.object(v, "_run_verify", side_effect=[
                 (1, remaining), (1, _scan(_ROWS_SAMPLE)), (0, "GATE: PASS ✓\n")]) as scan, \
             mock.patch.object(v, "_run_fix_worker", side_effect=self._edit_claude) as claude, \
             mock.patch.object(v, "_validate_verify_outputs", return_value=self.sheet):
            os.environ.pop("HTMLVIDEO_VERIFY_AUTO_OVERLAP", None)
            out = v.verify_frame(self.d, self.logger)
        self.assertEqual(out, self.sheet)
        self.assertEqual(claude.call_count, 1)
        self.assertEqual(scan.call_count, 3)
        self.assertIn('<div class="f5-stamp" data-layout-allow-overlap="true">',
                      self._read(self.d, "05-price.html"))

    def test_final_rescan_pass_is_accepted(self):
        remaining = _scan([], real_collision=[{
            "file": "compositions/frames/05-price.html",
            "selector": "h1.title", "container": "p.body"}])
        with mock.patch.dict(os.environ, {"HTMLVIDEO_VERIFY_FIX_ROUNDS": "1"}), \
             mock.patch.object(v, "_run_verify", side_effect=[
                 (1, remaining), (0, "GATE: PASS ✓\n")]), \
             mock.patch.object(v, "_run_fix_worker", side_effect=self._edit_claude), \
             mock.patch.object(v, "_validate_verify_outputs", return_value=self.sheet):
            self.assertEqual(v.verify_frame(self.d, self.logger), self.sheet)

    def test_final_rescan_still_failing_raises(self):
        remaining = _scan([], real_collision=[{
            "file": "compositions/frames/05-price.html",
            "selector": "h1.title", "container": "p.body"}])
        with mock.patch.dict(os.environ, {"HTMLVIDEO_VERIFY_FIX_ROUNDS": "1"}), \
             mock.patch.object(v, "_run_verify", side_effect=[
                 (1, remaining), (1, remaining)]), \
             mock.patch.object(v, "_run_fix_worker", side_effect=self._edit_claude):
            with self.assertRaises(RuntimeError) as ctx:
                v.verify_frame(self.d, self.logger)
        self.assertIn("after 1 fix rounds", str(ctx.exception))

    def test_remaining_unactionable_after_autofix_raises_without_model(self):
        leftover = (
            "── actionable summary ──\n  #2 tell only. No action.\n\n"
            "GATE: FAIL ✗ (…, 0 error finding(s))\n"
        )
        with mock.patch.object(v, "_run_verify",
                               side_effect=[(1, _scan(_ROWS_SAMPLE)), (1, leftover)]), \
             mock.patch.object(v, "_run_fix_worker") as claude:
            os.environ.pop("HTMLVIDEO_VERIFY_AUTO_OVERLAP", None)
            with self.assertRaises(RuntimeError) as ctx:
                v.verify_frame(self.d, self.logger)
        claude.assert_not_called()
        self.assertIn("0 actionable findings", str(ctx.exception))

    def test_prepare_runs_once_across_rounds(self):
        remaining = _scan([], real_collision=[{
            "file": "compositions/frames/05-price.html",
            "selector": "h1.title", "container": "p.body"}])
        with mock.patch.dict(os.environ, {"HTMLVIDEO_VERIFY_FIX_ROUNDS": "1"}), \
             mock.patch.object(v, "_run_verify", side_effect=[
                 (1, remaining), (1, _scan(_ROWS_SAMPLE)), (0, "GATE: PASS ✓\n")]) as scan, \
             mock.patch.object(v, "_run_fix_worker", side_effect=self._edit_claude), \
             mock.patch.object(v, "_validate_verify_outputs", return_value=self.sheet):
            os.environ.pop("HTMLVIDEO_VERIFY_AUTO_OVERLAP", None)
            v.verify_frame(self.d, self.logger)
        self.assertEqual(self.prep.call_count, 1)
        self.assertEqual(scan.call_count, 3)

    def test_prepare_failure_raises_without_verify_or_model(self):
        self.prep.return_value = (2, "✗ inject failed: boom")
        with mock.patch.object(v, "_run_verify") as verify, \
             mock.patch.object(v, "_run_fix_worker") as claude:
            with self.assertRaises(RuntimeError) as ctx:
                v.verify_frame(self.d, self.logger)
        self.assertIn("prepare failure", str(ctx.exception))
        self.assertIn("boom", str(ctx.exception))
        verify.assert_not_called()
        claude.assert_not_called()

    def test_visual_gate_fail_uses_visual_prompt_skips_overlap(self):
        prompts = []

        def fake_claude(project_dir, prompt, logger, skill):
            prompts.append(prompt)
            with open(os.path.join(project_dir, "compositions", "frames",
                                   "05-price.html"), "a") as f:
                f.write("<!-- pixels -->\n")
            return 0

        passed = "verify-all: MECHANICAL+VISUAL PASS\nVISUAL_GATE: PASS\n"
        with mock.patch.dict(os.environ, {}, clear=False), \
             mock.patch.object(v, "autofix_designed_overlays") as overlap, \
             mock.patch.object(v, "_run_verify", side_effect=[
                 (1, _visual_scan(with_payload=True)),
                 (0, passed),
             ]), \
             mock.patch.object(v, "_run_fix_worker", side_effect=fake_claude) as claude, \
             mock.patch.object(v, "_validate_verify_outputs", return_value=self.sheet):
            os.environ.pop("HTMLVIDEO_VERIFY_AUTO_OVERLAP", None)
            out = v.verify_frame(self.d, self.logger)
        self.assertEqual(out, self.sheet)
        overlap.assert_not_called()
        claude.assert_called_once()
        self.assertEqual(len(prompts), 1)
        prompt = prompts[0]
        self.assertIn("pixels", prompt.lower())
        self.assertIn("visual", prompt.lower())
        self.assertIn("collapse", prompt.lower())
        self.assertIn("empty", prompt.lower())
        self.assertIn("VISUAL_GATE: FAIL", prompt)
        self.assertIn("frame-03.png", prompt)
        self.assertNotIn("known-failures.mjs", prompt)
        self.assertNotIn("── actionable summary ──", prompt)

    def test_visual_zero_edit_raises_without_overlap(self):
        with mock.patch.object(v, "autofix_designed_overlays") as overlap, \
             mock.patch.object(v, "_run_verify", return_value=(1, _visual_scan())), \
             mock.patch.object(v, "_run_fix_worker", return_value=0):
            os.environ.pop("HTMLVIDEO_VERIFY_AUTO_OVERLAP", None)
            with self.assertRaises(RuntimeError) as ctx:
                v.verify_frame(self.d, self.logger)
        overlap.assert_not_called()
        self.assertIn("made no changes", str(ctx.exception))

    def test_mechanical_numbered_action_uses_old_prompt(self):
        prompts = []

        def fake_claude(project_dir, prompt, logger, skill):
            prompts.append(prompt)
            with open(os.path.join(project_dir, "compositions", "frames",
                                   "05-price.html"), "a") as f:
                f.write("<!-- mechanical -->\n")
            return 0

        passed = "verify-all: MECHANICAL+VISUAL PASS\nVISUAL_GATE: PASS\n"
        with mock.patch.dict(os.environ, {}, clear=False), \
             mock.patch.object(v, "_run_verify", side_effect=[
                 (1, _mechanical_scan()),
                 (0, passed),
             ]), \
             mock.patch.object(v, "_run_fix_worker", side_effect=fake_claude), \
             mock.patch.object(v, "_validate_verify_outputs", return_value=self.sheet):
            os.environ.pop("HTMLVIDEO_VERIFY_AUTO_OVERLAP", None)
            self.assertEqual(v.verify_frame(self.d, self.logger), self.sheet)
        self.assertEqual(len(prompts), 1)
        self.assertIn("known-failures.mjs", prompts[0])
        self.assertIn("── actionable summary ──", prompts[0])
        self.assertIn("GATE: FAIL", prompts[0])
        self.assertNotIn("VISUAL_GATE:", prompts[0])

    def test_both_gates_pass_does_not_call_model(self):
        passed = "GATE: PASS ✓\nVISUAL_GATE: PASS\nverify-all: MECHANICAL+VISUAL PASS\n"
        before = self._read(self.d, "05-price.html")
        out, scan, claude = self._run([(0, passed)])
        self.assertEqual(out, self.sheet)
        self.assertEqual(scan.call_count, 1)
        claude.assert_not_called()
        self.assertEqual(before, self._read(self.d, "05-price.html"))


class VerifyFramePrepareTest(unittest.TestCase):
    def test_run_verify_phase_cmd_and_cwd(self):
        d = tempfile.mkdtemp(prefix="verify-phase-")
        self.addCleanup(shutil.rmtree, d, True)
        logger = logging.getLogger("test.verify.phase")
        proc = subprocess.CompletedProcess(args=[], returncode=1, stdout="x", stderr="")
        with mock.patch.object(v.subprocess, "run", return_value=proc) as run:
            rc, _out = v._run_verify(d, logger)
        self.assertEqual(rc, 1)
        args, kwargs = run.call_args
        self.assertEqual(
            args[0],
            ["node", v.VERIFY_ALL_SCRIPT, "--videodir", d, "--phase", "verify"],
        )
        self.assertEqual(kwargs["cwd"], d)
        self.assertEqual(kwargs["timeout"], 900)

        with mock.patch.object(v.subprocess, "run", return_value=proc) as run:
            v._run_prepare(d, logger)
        args, kwargs = run.call_args
        self.assertEqual(
            args[0],
            ["node", v.VERIFY_ALL_SCRIPT, "--videodir", d, "--phase", "prepare"],
        )
        self.assertEqual(kwargs["cwd"], d)
        self.assertEqual(kwargs["timeout"], 300)

    def test_run_verify_phase_timeout_returns_2(self):
        d = tempfile.mkdtemp(prefix="verify-phase-")
        self.addCleanup(shutil.rmtree, d, True)
        logger = logging.getLogger("test.verify.phase")
        with mock.patch.object(
            v.subprocess, "run",
            side_effect=subprocess.TimeoutExpired(cmd="node", timeout=900),
        ):
            rc, out = v._run_verify(d, logger)
        self.assertEqual(rc, 2)
        self.assertIn("--phase verify timed out", out)


class FixPromptTest(unittest.TestCase):
    def test_prompt_trims_waterfall_and_payload(self):
        os.environ.pop("HTMLVIDEO_VERIFY_FIX_FULL_SCAN", None)
        p = v._build_fix_prompt(_scan(_ROWS_SAMPLE), "/abs/proj")
        self.assertIn("── actionable summary ──", p)
        self.assertIn("GATE: FAIL", p)
        self.assertIn("✗ [Layout] content_overlap", p)
        self.assertNotIn("frame-selfcheck: 7/7 PASS", p)
        self.assertNotIn("[Contrast]", p)
        self.assertNotIn("AT: 1,2,3", p)
        self.assertNotIn(ao.FINDINGS_JSON_PREFIX.strip(), p)
        self.assertIn("Project root (absolute): /abs/proj", p)

    def test_full_scan_rollback(self):
        with mock.patch.dict(os.environ, {"HTMLVIDEO_VERIFY_FIX_FULL_SCAN": "1"}):
            p = v._build_fix_prompt(_scan(_ROWS_SAMPLE))
        self.assertIn("frame-selfcheck: 7/7 PASS", p)
        self.assertNotIn(ao.FINDINGS_JSON_PREFIX.strip(), p)

    def test_missing_summary_falls_back_to_full(self):
        os.environ.pop("HTMLVIDEO_VERIFY_FIX_FULL_SCAN", None)
        p = v._build_fix_prompt("weird output without header\nGATE: FAIL ✗\n")
        self.assertIn("weird output without header", p)

    def test_reply_contract(self):
        p = v._build_fix_prompt(_scan(_ROWS_SAMPLE))
        self.assertIn("fixed <n>", p)
        self.assertIn("fixed 0", p)
        self.assertNotIn("list — one line each", p)
        self.assertNotIn("do NOT read the whole file first", p)
        self.assertIn("Read each target file (absolute path) at most ONCE, then Edit", p)
        self.assertIn("Do NOT\n  Grep / Glob", p)

    def test_trim_keeps_error_detail_lines(self):
        os.environ.pop("HTMLVIDEO_VERIFY_FIX_FULL_SCAN", None)
        scan = (
            "── transitions verify ──\n"
            "  ✗ exit 1 — transitions verify failed\n"
            "      boundary 03→04: no injected block found\n"
            "      boundary 05→06: duration 0.6 != 0.5\n"
            "\n"
            "── check ──\n"
            "  ✗ [Layout] content_overlap in compositions/frames/05.html — x\n"
            "    Fix: give each block its own zone\n"
            "  ⚠ [Contrast] contrast_aa_failure — y\n"
            "      contrast detail must not leak\n"
            "  ✓ fine\n"
            "── actionable summary ──\n  1) transitions verify failures\n"
            "\nGATE: FAIL ✗ (…, 2 error finding(s))\n"
        )
        p = v._build_fix_prompt(scan)
        self.assertIn("boundary 03→04: no injected block found", p)
        self.assertIn("boundary 05→06: duration 0.6 != 0.5", p)
        self.assertIn("Fix: give each block its own zone", p)
        self.assertNotIn("[Contrast]", p)
        self.assertNotIn("contrast detail must not leak", p)
        self.assertNotIn("✓ fine", p)

    def test_visual_prompt_is_pixels_not_mechanical_playbook(self):
        p = v._build_visual_fix_prompt(_visual_scan(), "/abs/proj")
        self.assertIn("pixels", p.lower())
        self.assertIn("visual", p.lower())
        self.assertIn("collapse means layout collapse", p)
        self.assertIn("empty means missing content", p)
        self.assertIn("frame-03.png", p)
        self.assertIn("frame-05.png", p)
        self.assertIn("compositions/frames", p)
        self.assertIn("fixed <n>", p)
        self.assertIn("VISUAL_GATE: FAIL", p)
        self.assertIn("Project root (absolute): /abs/proj", p)
        self.assertIn("Do NOT run verify-all / lint / check / snapshot", p)
        self.assertNotIn("known-failures.mjs", p)
        self.assertNotIn("── actionable summary ──", p)
        self.assertNotIn("GATE: PASS", p)

    def test_split_scan_filters_sibling_files_from_summary(self):
        scan = (
            "── error findings ──\n"
            "    ✗ gsap_exit_missing_hard_kill  compositions/frames/01-buy.html — exit on #ticker\n"
            "    ✗ gsap_exit_missing_hard_kill  compositions/frames/07-rules.html — exit on .f7-cap\n"
            "\n"
            "── actionable summary ──\n"
            "  • google_fonts_import (non-blocking) — ignore.\n"
            "  1) other lint errors — Fix the named file (compositions/frames/01-buy.html: exit on #ticker; compositions/frames/07-rules.html: exit on .f7-cap). Do not act on google_fonts_import.\n"
            "\nGATE: FAIL ✗ (2 error finding(s))\n"
        )
        frags, _ = v._split_scan_by_file(scan)
        self.assertEqual(set(frags.keys()), {
            "compositions/frames/01-buy.html",
            "compositions/frames/07-rules.html",
        })
        self.assertIn("01-buy.html", frags["compositions/frames/01-buy.html"])
        self.assertNotIn("07-rules.html", frags["compositions/frames/01-buy.html"])
        self.assertIn("07-rules.html", frags["compositions/frames/07-rules.html"])
        self.assertNotIn("01-buy.html", frags["compositions/frames/07-rules.html"])
        p1 = v._build_fix_prompt_from_fragment(
            frags["compositions/frames/01-buy.html"], "/abs/proj", "scan findings",
            target_file="compositions/frames/01-buy.html",
        )
        self.assertIn("Scope: fix ONLY `compositions/frames/01-buy.html`", p1)

    def test_single_file_small_html_is_inlined_and_toggleable(self):
        d = tempfile.mkdtemp(prefix="verify-inline-")
        self.addCleanup(shutil.rmtree, d, True)
        frames = os.path.join(d, "compositions", "frames")
        os.makedirs(frames)
        with open(os.path.join(frames, "01-hook.html"), "w", encoding="utf-8") as f:
            f.write("<template><div class=\"word\">BUY</div></template>\n")
        scan = (
            "── check ──\n"
            "  ✗ [Layout] content_overlap in compositions/frames/01-hook.html — div.word overlaps div.sub\n"
            "── actionable summary ──\n"
            "  1) content_overlap — real_collision×1 (compositions/frames/01-hook.html: div.word overlaps div.sub)\n"
            "GATE: FAIL ✗ (1 error finding(s))\n"
        )
        os.environ.pop("HTMLVIDEO_VERIFY_INLINE_FILE", None)
        p = v._build_fix_prompt(scan, d)
        self.assertIn("── current file (", p)
        self.assertIn("1\t<template><div class=\"word\">BUY</div></template>", p)
        with mock.patch.dict(os.environ, {"HTMLVIDEO_VERIFY_INLINE_FILE": "0"}):
            p_off = v._build_fix_prompt(scan, d)
        self.assertNotIn("── current file (", p_off)

    def test_truncated_worker_with_landed_edits_proceeds_to_rescan(self):
        d = tempfile.mkdtemp(prefix="verify-trunc-")
        self.addCleanup(shutil.rmtree, d, True)
        frames = os.path.join(d, "compositions", "frames")
        os.makedirs(frames)
        target = os.path.join(frames, "01-hook.html")
        with open(target, "w", encoding="utf-8") as f:
            f.write("<template>before</template>\n")
        logger = logging.getLogger("test.verify.trunc")

        def edit_then_truncate(project_dir, prompt, log, label):
            with open(target, "w", encoding="utf-8") as f:
                f.write("<template>after</template>\n")
            return v.TRUNCATED_RC

        scan = (
            "── check ──\n"
            "  ✗ [Layout] content_overlap in compositions/frames/01-hook.html — x\n"
            "── actionable summary ──\n"
            "  1) content_overlap — reposition\n"
            "GATE: FAIL ✗ (1 error finding(s))\n"
        )
        with mock.patch.object(v, "_run_fix_worker", side_effect=edit_then_truncate), \
             mock.patch.object(v, "_run_verify", return_value=(0, "GATE: PASS ✓\n")) as rescan, \
             self.assertLogs("test.verify.trunc", level="WARNING") as logs:
            rc, _ = v._apply_model_fix(d, scan, 1, logger)
        self.assertEqual(rc, 0)
        rescan.assert_called_once()
        self.assertTrue(any("after writing edits" in m for m in logs.output))

        # Without edits, TRUNCATED_RC is retried once at a raised cap, then raises.
        with mock.patch.object(v, "_run_fix_worker", return_value=v.TRUNCATED_RC) as w:
            with self.assertRaises(RuntimeError) as ctx:
                v._apply_model_fix(d, scan, 1, logger)
        self.assertIn("truncated", str(ctx.exception))
        self.assertEqual(w.call_count, 2)
        self.assertEqual(w.call_args.kwargs.get("max_output"), v._TRUNC_RETRY_MAX_OUTPUT)

    def test_truncated_zero_edit_retry_lands_edit_and_rescans(self):
        d = tempfile.mkdtemp(prefix="verify-trunc-retry-")
        self.addCleanup(shutil.rmtree, d, True)
        frames = os.path.join(d, "compositions", "frames")
        os.makedirs(frames)
        target = os.path.join(frames, "01-hook.html")
        with open(target, "w", encoding="utf-8") as f:
            f.write("<template>before</template>\n")
        logger = logging.getLogger("test.verify.trunc_retry")
        calls = []

        def worker(project_dir, prompt, log, label, max_output=None):
            calls.append(max_output)
            if max_output is None:
                return v.TRUNCATED_RC
            with open(target, "w", encoding="utf-8") as f:
                f.write("<template>after</template>\n")
            return 0

        scan = (
            "── check ──\n"
            "  ✗ [Layout] content_overlap in compositions/frames/01-hook.html — x\n"
            "── actionable summary ──\n"
            "  1) content_overlap — reposition\n"
            "GATE: FAIL ✗ (1 error finding(s))\n"
        )
        with mock.patch.object(v, "_run_fix_worker", side_effect=worker), \
             mock.patch.object(v, "_run_verify", return_value=(0, "GATE: PASS ✓\n")) as rescan:
            rc, _ = v._apply_model_fix(d, scan, 1, logger)
        self.assertEqual(rc, 0)
        self.assertEqual(calls, [None, v._TRUNC_RETRY_MAX_OUTPUT])
        rescan.assert_called_once()

        # HTMLVIDEO_VERIFY_TRUNC_RETRY_MAX_OUTPUT=0 restores fail-fast (no retry).
        with open(target, "w", encoding="utf-8") as f:
            f.write("<template>before</template>\n")
        with mock.patch.dict(os.environ, {"HTMLVIDEO_VERIFY_TRUNC_RETRY_MAX_OUTPUT": "0"}), \
             mock.patch.object(v, "_run_fix_worker", return_value=v.TRUNCATED_RC) as w:
            with self.assertRaises(RuntimeError):
                v._apply_model_fix(d, scan, 1, logger)
        self.assertEqual(w.call_count, 1)

    def test_run_verify_phase_logs_findings_on_failure(self):
        d = tempfile.mkdtemp(prefix="verify-log-")
        self.addCleanup(shutil.rmtree, d, True)
        logger = logging.getLogger("test.verify.log")
        proc = subprocess.CompletedProcess(
            args=[], returncode=1,
            stdout=(
                "── check ──\n"
                "  ✗ [Layout] content_overlap in compositions/frames/01.html — div.word overlaps div.sub\n"
                "── actionable summary ──\n"
                "  1) content_overlap — reposition\n"
                "GATE: FAIL ✗ (1 error finding(s))\n"
            ),
            stderr="",
        )
        with mock.patch.object(v.subprocess, "run", return_value=proc), \
             self.assertLogs("test.verify.log", level="INFO") as logs:
            rc, _ = v._run_verify(d, logger)
        self.assertEqual(rc, 1)
        joined = "\n".join(logs.output)
        self.assertIn("verify-all verify findings:", joined)
        self.assertIn("div.word overlaps div.sub", joined)

    def test_verify_pixels_catches_empty_main_stage_masked_by_caption_band(self):
        import importlib.util
        from PIL import Image, ImageDraw
        spec = importlib.util.spec_from_file_location("verify_pixels", "/app/scripts/verify-pixels.py")
        vp = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(vp)

        d = tempfile.mkdtemp(prefix="vp-stage-")
        self.addCleanup(shutil.rmtree, d, True)
        img_path = os.path.join(d, "frame-01.png")
        # Cream 1920x1080 canvas with ZERO pixels in top 83%, dark caption pill in bottom 17%
        img = Image.new("RGB", (1920, 1080), (245, 245, 240))
        draw = ImageDraw.Draw(img)
        draw.rectangle([560, 930, 1360, 1010], fill=(26, 26, 26))
        img.save(img_path)
        res = vp.analyze(img_path)
        self.assertGreaterEqual(res["content_pct"], 0.2)
        self.assertEqual(res["stage_content_pct"], 0.0)
        self.assertTrue(
            any(sev == "FAIL" and "empty main stage" in msg for sev, msg in res["findings"]),
            res["findings"],
        )

    def test_anti_silencing_revert_skips_rescan_and_injects_next_round_note(self):
        d = tempfile.mkdtemp(prefix="verify-antisilence-")
        self.addCleanup(shutil.rmtree, d, True)
        frames = os.path.join(d, "compositions", "frames")
        os.makedirs(frames)
        for name in ("hyperframes.json", "index.html", "STORYBOARD.md"):
            with open(os.path.join(d, name), "w") as f:
                f.write("x\n")
        target = os.path.join(frames, "07-sell.html")
        orig = '<template><span class="f7-verdict-word">Sell</span><style>.a{}</style><script></script></template>\n'
        with open(target, "w", encoding="utf-8") as f:
            f.write(orig)
        sheet = os.path.join(d, "snapshots", "contact-sheet.jpg")
        os.makedirs(os.path.dirname(sheet), exist_ok=True)
        with open(sheet, "wb") as f:
            f.write(b"jpg")
        scan = (
            "── check ──\n"
            "  ✗ [Layout] content_overlap in compositions/frames/07-sell.html — span.f7-verdict-word overlaps #f7-sell-pill\n"
            "── actionable summary ──\n"
            "  1) content_overlap — real_collision×1 (compositions/frames/07-sell.html: span.f7-verdict-word overlaps #f7-sell-pill)\n"
            "GATE: FAIL ✗ (1 error finding(s))\n"
        )
        prompts = []

        def fake_worker(project_dir, prompt, log, label, max_output=None):
            prompts.append(prompt)
            if len(prompts) == 1:
                # Round 1: blanket allow-overlap only (no style/script change) -> reverted
                with open(target, "w", encoding="utf-8") as f:
                    f.write(orig.replace('class="f7-verdict-word"', 'class="f7-verdict-word" data-layout-allow-overlap="true"'))
            else:
                # Round 2: genuine CSS/GSAP edit -> accepted
                with open(target, "w", encoding="utf-8") as f:
                    f.write(orig.replace(".a{}", ".a{top:-3cqh;}"))
            return 0

        logger = logging.getLogger("test.verify.antisilence")
        with mock.patch.object(v, "_run_prepare", return_value=(0, "ok\n")), \
             mock.patch.object(v, "_run_verify", side_effect=[
                 (1, scan),
                 (0, "GATE: PASS ✓\nVISUAL_GATE: PASS\n"),
             ]) as run_verify, \
             mock.patch.object(v, "_run_fix_worker", side_effect=fake_worker):
            out = v.verify_frame(d, logger)
        self.assertEqual(out, sheet)
        # Only 2 verify scans total (initial + after round 2); round 1 revert skipped rescan!
        self.assertEqual(run_verify.call_count, 2)
        self.assertEqual(len(prompts), 2)
        self.assertNotIn("PREVIOUS EDIT REJECTED BY ANTI-SILENCING GUARD", prompts[0])
        self.assertIn("PREVIOUS EDIT REJECTED BY ANTI-SILENCING GUARD", prompts[1])


class VerifySoftFailDegradedPassTest(unittest.TestCase, _ProjectMixin):
    def setUp(self):
        self.d = self._make_project()
        self.logger = logging.getLogger("test.verify.softfail")
        self.sheet = os.path.join(self.d, "snapshots", "contact-sheet.jpg")
        os.makedirs(os.path.dirname(self.sheet), exist_ok=True)
        with open(self.sheet, "wb") as f:
            f.write(b"jpg")
        p = mock.patch.object(v, "_run_prepare", return_value=(0, "verify-all: prepare done ✓\n"))
        self.prep = p.start()
        self.addCleanup(p.stop)

    def _soft_scan(self, **payload_overrides) -> str:
        payload = {
            "version": 1,
            "designed_overlay": [],
            "real_collision": [
                {
                    "file": "compositions/frames/07-sell.html",
                    "code": "content_overlap",
                    "selector": "span.f7-verdict-word",
                    "container": "#f7-sell-pill",
                    "reason": 'weak decorative token "pill" over text block',
                    "autofix_ok": False,
                    "mark_side": None,
                }
            ],
            "ambiguous": [],
            "other_check_errors": 0,
            "non_overlap_errors": [],
            "lint_errors": 0,
            "lint_error_codes": [],
            "digit_led_selectors": 0,
            "selfcheck_other_fails": 0,
            "transitions_ok": True,
        }
        payload.update(payload_overrides)
        return (
            "══ verify-all [verify] ══\n"
            "── check ──\n"
            "  ✗ [Layout] content_overlap in compositions/frames/07-sell.html — span.f7-verdict-word overlaps #f7-sell-pill\n"
            "── actionable summary ──\n"
            "  1) content_overlap — real_collision×1\n"
            "GATE: FAIL ✗ (1 error finding(s))\n"
            + ao.FINDINGS_JSON_PREFIX + json.dumps(payload) + "\n"
        )

    def _edit_frame(self, project_dir, prompt, logger, label, max_output=None):
        with open(os.path.join(project_dir, "compositions", "frames", "05-price.html"), "a") as f:
            f.write("<!-- edit -->\n")
        return 0

    def test_degraded_pass_after_max_rounds_when_visual_gate_passes(self):
        scan = self._soft_scan()
        with mock.patch.dict(os.environ, {"HTMLVIDEO_VERIFY_FIX_ROUNDS": "1"}, clear=False), \
             mock.patch.object(v, "_run_verify", side_effect=[(1, scan), (1, scan)]), \
             mock.patch.object(v, "_run_fix_worker", side_effect=self._edit_frame), \
             mock.patch.object(v, "_run_visual_only", return_value=(0, "VISUAL_GATE: PASS\n")) as vis, \
             self.assertLogs("test.verify.softfail", level="WARNING") as logs:
            os.environ.pop("HTMLVIDEO_VERIFY_SOFT_FAIL_MAX_ERRORS", None)
            out = v.verify_frame(self.d, self.logger)
        self.assertEqual(out, self.sheet)
        vis.assert_called_once()
        self.assertTrue(any("VERIFY_DEGRADED_PASS" in m for m in logs.output))
        marker = os.path.join(self.d, v.DEGRADED_MARKER_FILENAME)
        self.assertTrue(os.path.isfile(marker))
        with open(marker, encoding="utf-8") as fh:
            data = json.load(fh)
        self.assertEqual(data["status"], "degraded_pass")
        self.assertEqual(data["count"], 1)
        self.assertEqual(data["findings"][0]["code"], "content_overlap")

    def test_caption_keepout_overlap_blocks_soft_fail(self):
        # P0-6: single-frame caption overlap is allowed by default (<= 2 caption frames)
        # so visual pixel gate can decide, while >2 caption frames or max_caption_frames=0 blocks.
        one_frame = [{
            "file": "compositions/frames/07-sell.html",
            "code": "content_overlap",
            "selector": "div.cap-sub",
            "container": "#caption-word-12-0",
        }]
        ok_strict, reason_strict, _ = v.evaluate_soft_fail(
            self._soft_scan(real_collision=one_frame),
            max_caption_frames=0,
        )
        self.assertFalse(ok_strict)
        self.assertIn("caption_keepout", reason_strict)

        ok_one, detail_one, rows_one = v.evaluate_soft_fail(
            self._soft_scan(real_collision=one_frame)
        )
        self.assertTrue(ok_one, detail_one)
        self.assertEqual(len(rows_one), 1)
        self.assertTrue(rows_one[0]["is_caption_keepout"])

        three_cap_frames = [
            {
                "file": f"compositions/frames/0{i}.html",
                "code": "content_overlap",
                "selector": "span.footer-tag",
                "container": f"#caption-word-{i}-0",
            }
            for i in (1, 2, 3)
        ]
        ok_three, reason_three, _ = v.evaluate_soft_fail(
            self._soft_scan(real_collision=three_cap_frames),
            max_frames=5,
            max_errors=5,
        )
        self.assertFalse(ok_three)
        self.assertIn("caption_keepout_frames=3>2", reason_three)

    def test_p06_dedup_collapses_per_word_caption_overlaps(self):
        # Reproduces 2026-12-18 6b249fe8 F7: 2 elements overlapping 26 caption words.
        rows = []
        for idx in range(13):
            rows.append({
                "file": "compositions/frames/07-breadth-of-study.html",
                "code": "content_overlap",
                "selector": "span.open-mark",
                "container": f"#caption-word-128-{idx}",
            })
            rows.append({
                "file": "compositions/frames/07-breadth-of-study.html",
                "code": "content_overlap",
                "selector": f"#caption-word-129-{idx}",
                "container": "span.open-label",
            })
        ok, detail, unique_rows = v.evaluate_soft_fail(
            self._soft_scan(real_collision=rows),
            total_frames=12,
        )
        self.assertTrue(ok, detail)
        self.assertEqual(len(unique_rows), 2)
        self.assertEqual(sum(r["raw_occurrences"] for r in unique_rows), 26)
        self.assertIn("×13", detail)

    def test_p06_dynamic_thresholds_scale_with_total_frames(self):
        # 16-frame video: 25% cap = 4 unique defects / 4 frames.
        four_frames_four_defects = [
            {
                "file": f"compositions/frames/0{i}.html",
                "code": "canvas_overflow",
                "section": "Layout",
                "selector": f"#el-{i}",
                "container": "#root",
            }
            for i in range(1, 5)
        ]
        scan_4 = self._soft_scan(
            real_collision=[],
            other_check_errors=4,
            non_overlap_errors=four_frames_four_defects,
        )
        ok_default, _, _ = v.evaluate_soft_fail(scan_4)
        self.assertFalse(ok_default)
        ok_scaled, detail_scaled, unique_rows = v.evaluate_soft_fail(scan_4, total_frames=16)
        self.assertTrue(ok_scaled, detail_scaled)
        self.assertEqual(len(unique_rows), 4)

        five_frames = four_frames_four_defects + [{
            "file": "compositions/frames/05.html",
            "code": "canvas_overflow",
            "section": "Layout",
            "selector": "#el-5",
            "container": "#root",
        }]
        scan_5 = self._soft_scan(
            real_collision=[],
            other_check_errors=5,
            non_overlap_errors=five_frames,
        )
        ok_5, reason_5, _ = v.evaluate_soft_fail(scan_5, total_frames=16)
        self.assertFalse(ok_5)
        self.assertIn("too_many_errors=5>4", reason_5)

    def test_p06_best_round_rollback_restores_regressed_frame_and_degrades(self):
        f7_path = os.path.join(self.d, "compositions", "frames", "07-breadth-of-study.html")
        orig_html = "<template><div id='root' style='padding-bottom:17cqh'>clean-r2</div></template>\n"
        bad_html = "<template><div id='root' style='padding-bottom:4cqh'>broken-r3</div></template>\n"
        with open(f7_path, "w", encoding="utf-8") as fh:
            fh.write(orig_html)

        pre_scan = self._soft_scan(
            real_collision=[],
            other_check_errors=2,
            non_overlap_errors=[
                {
                    "file": "compositions/frames/07-breadth-of-study.html",
                    "code": "canvas_overflow",
                    "section": "Layout",
                    "selector": "p.kicker",
                    "container": "#root",
                },
                {
                    "file": "compositions/frames/07-breadth-of-study.html",
                    "code": "canvas_overflow",
                    "section": "Layout",
                    "selector": "#hline1",
                    "container": "#root",
                },
            ],
        )
        regressed_scan = self._soft_scan(
            real_collision=[
                {
                    "file": "compositions/frames/07-breadth-of-study.html",
                    "code": "content_overlap",
                    "selector": "span.open-label",
                    "container": f"#caption-word-128-{i}",
                }
                for i in range(10)
            ],
        )

        def worker_breaks_f7(project_dir, prompt, logger, label, max_output=None):
            with open(f7_path, "w", encoding="utf-8") as fh:
                fh.write(bad_html)
            return 0

        with mock.patch.dict(os.environ, {"HTMLVIDEO_VERIFY_FIX_ROUNDS": "1"}, clear=False), \
             mock.patch.object(v, "_run_verify", side_effect=[(1, pre_scan), (1, regressed_scan)]) as rv, \
             mock.patch.object(v, "_run_fix_worker", side_effect=worker_breaks_f7), \
             mock.patch.object(v, "_run_visual_only", return_value=(0, "VISUAL_GATE: PASS\n")) as vis, \
             self.assertLogs("test.verify.softfail", level="WARNING") as logs:
            os.environ.pop("HTMLVIDEO_VERIFY_SOFT_FAIL_MAX_ERRORS", None)
            out = v.verify_frame(self.d, self.logger)

        self.assertEqual(out, self.sheet)
        # Full rollback reuses pre_scan without a 3rd verify subprocess call
        self.assertEqual(rv.call_count, 2)
        vis.assert_called_once()
        # Disk file restored to pre-round clean HTML
        with open(f7_path, encoding="utf-8") as fh:
            self.assertEqual(fh.read(), orig_html)
        self.assertTrue(any("VERIFY_BEST_ROUND_ROLLBACK" in m for m in logs.output))
        self.assertTrue(any("VERIFY_DEGRADED_PASS" in m for m in logs.output))
        with open(os.path.join(self.d, v.DEGRADED_MARKER_FILENAME), encoding="utf-8") as fh:
            marker = json.load(fh)
        self.assertEqual(marker["unique_count"], 2)
        self.assertEqual(marker["raw_count"], 2)
        self.assertEqual(marker["rolled_back_frames"], ["compositions/frames/07-breadth-of-study.html"])

    def test_p06_partial_rollback_keeps_improved_frame_and_reverts_only_regressed(self):
        f5_path = os.path.join(self.d, "compositions", "frames", "05-price.html")
        f7_path = os.path.join(self.d, "compositions", "frames", "07-sell.html")
        with open(f5_path, "w", encoding="utf-8") as fh:
            fh.write("<template>f5-before</template>\n")
        with open(f7_path, "w", encoding="utf-8") as fh:
            fh.write("<template>f7-before</template>\n")

        pre_scan = self._soft_scan(real_collision=[
            {"file": "compositions/frames/05-price.html", "code": "content_overlap",
             "selector": "#p1", "container": "#p2"},
            {"file": "compositions/frames/07-sell.html", "code": "content_overlap",
             "selector": "#s1", "container": "#s2"},
        ])
        # After round 1: f5 fixed (0 errors), f7 regressed to caption overlap
        mid_scan = self._soft_scan(real_collision=[
            {"file": "compositions/frames/07-sell.html", "code": "content_overlap",
             "selector": "#s1", "container": "#caption-word-5-0"},
        ])
        # Post-rollback rescan reflects kept f5 fix + restored f7
        post_scan = self._soft_scan(real_collision=[
            {"file": "compositions/frames/07-sell.html", "code": "content_overlap",
             "selector": "#s1", "container": "#s2"},
        ])

        def worker_edits_both(project_dir, prompt, logger, label, max_output=None):
            with open(f5_path, "w", encoding="utf-8") as fh:
                fh.write("<template>f5-fixed</template>\n")
            with open(f7_path, "w", encoding="utf-8") as fh:
                fh.write("<template>f7-broken</template>\n")
            return 0

        with mock.patch.dict(os.environ, {"HTMLVIDEO_VERIFY_FIX_ROUNDS": "1"}, clear=False), \
             mock.patch.object(v, "_run_verify", side_effect=[(1, pre_scan), (1, mid_scan), (1, post_scan)]) as rv, \
             mock.patch.object(v, "_run_fix_worker", side_effect=worker_edits_both), \
             mock.patch.object(v, "_run_visual_only", return_value=(0, "VISUAL_GATE: PASS\n")):
            os.environ.pop("HTMLVIDEO_VERIFY_SOFT_FAIL_MAX_ERRORS", None)
            out = v.verify_frame(self.d, self.logger)

        self.assertEqual(out, self.sheet)
        self.assertEqual(rv.call_count, 3)
        with open(f5_path, encoding="utf-8") as fh:
            self.assertEqual(fh.read(), "<template>f5-fixed</template>\n")
        with open(f7_path, encoding="utf-8") as fh:
            self.assertEqual(fh.read(), "<template>f7-before</template>\n")

    def test_p06_rollback_never_reverts_lint_fix_opening_layout_check(self):
        f5_path = os.path.join(self.d, "compositions", "frames", "05-price.html")
        before_snap = {"compositions/frames/05-price.html": "<template>before</template>"}
        after_snap = {"compositions/frames/05-price.html": "<template>after</template>"}
        with open(f5_path, "w", encoding="utf-8") as fh:
            fh.write(after_snap["compositions/frames/05-price.html"])

        lint_scan = self._soft_scan(real_collision=[], lint_errors=1)
        layout_scan = self._soft_scan(real_collision=[
            {"file": "compositions/frames/05-price.html", "code": "content_overlap",
             "selector": "#a", "container": "#b"},
        ], lint_errors=0)
        rolled = v._rollback_regressed_frames(
            self.d, before_snap, after_snap, lint_scan, layout_scan, 1, self.logger
        )
        self.assertEqual(rolled, [])
        with open(f5_path, encoding="utf-8") as fh:
            self.assertEqual(fh.read(), "<template>after</template>")

    def test_fatal_blockers_decline_soft_fail(self):
        cases = [
            {"lint_errors": 1},
            {"digit_led_selectors": 1},
            {"selfcheck_other_fails": 1},
            {"transitions_ok": False},
            {
                "real_collision": [],
                "other_check_errors": 1,
                "non_overlap_errors": [{
                    "file": "compositions/frames/03.html",
                    "code": "text_not_painted",
                    "section": "Layout",
                    "selector": "#qmark",
                    "container": "",
                }],
            },
            {
                "real_collision": [],
                "other_check_errors": 1,
                "non_overlap_errors": [{
                    "file": "compositions/frames/02.html",
                    "code": "content_overlap",
                    "section": "Runtime",
                    "selector": "#x",
                    "container": "",
                }],
            },
        ]
        for overrides in cases:
            ok, _reason, _ = v.evaluate_soft_fail(self._soft_scan(**overrides))
            self.assertFalse(ok, f"expected hard fail for {overrides}")

    def test_thresholds_enforce_max_errors_and_max_frames(self):
        four_errors = [
            {"file": "compositions/frames/07-sell.html", "code": "content_overlap",
             "selector": f"#a{i}", "container": f"#b{i}"}
            for i in range(4)
        ]
        ok, reason, _ = v.evaluate_soft_fail(self._soft_scan(real_collision=four_errors))
        self.assertFalse(ok)
        self.assertIn("too_many_errors", reason)

        three_frames = [
            {"file": f"compositions/frames/0{i}.html", "code": "content_overlap",
             "selector": "#a", "container": "#b"}
            for i in (1, 2, 3)
        ]
        ok, reason, _ = v.evaluate_soft_fail(self._soft_scan(real_collision=three_frames))
        self.assertFalse(ok)
        self.assertIn("too_many_frames", reason)

    def test_visual_gate_fail_blocks_degraded_pass(self):
        scan = self._soft_scan()
        with mock.patch.dict(os.environ, {"HTMLVIDEO_VERIFY_FIX_ROUNDS": "1"}, clear=False), \
             mock.patch.object(v, "_run_verify", side_effect=[(1, scan), (1, scan)]), \
             mock.patch.object(v, "_run_fix_worker", side_effect=self._edit_frame), \
             mock.patch.object(v, "_run_visual_only", return_value=(1, "VISUAL_GATE: FAIL\n")):
            with self.assertRaises(RuntimeError) as ctx:
                v.verify_frame(self.d, self.logger)
        self.assertIn("after 1 fix rounds", str(ctx.exception))

    def test_soft_fail_disabled_by_env_var(self):
        scan = self._soft_scan()
        with mock.patch.dict(
            os.environ,
            {"HTMLVIDEO_VERIFY_FIX_ROUNDS": "1", "HTMLVIDEO_VERIFY_SOFT_FAIL_MAX_ERRORS": "0"},
            clear=False,
        ), \
             mock.patch.object(v, "_run_verify", side_effect=[(1, scan), (1, scan)]), \
             mock.patch.object(v, "_run_fix_worker", side_effect=self._edit_frame), \
             mock.patch.object(v, "_run_visual_only") as vis:
            with self.assertRaises(RuntimeError):
                v.verify_frame(self.d, self.logger)
        vis.assert_not_called()

    def test_mid_loop_zero_edit_stall_degrades_or_hands_off_to_visual_fix(self):
        scan = self._soft_scan()
        # Case A: round 1 stalls with 0 edits, visual gate PASS → immediate degraded pass
        with mock.patch.dict(os.environ, {"HTMLVIDEO_VERIFY_FIX_ROUNDS": "3"}, clear=False), \
             mock.patch.object(v, "_run_verify", return_value=(1, scan)), \
             mock.patch.object(v, "_run_fix_worker", return_value=0) as claude, \
             mock.patch.object(v, "_run_visual_only", return_value=(0, "VISUAL_GATE: PASS\n")) as vis:
            os.environ.pop("HTMLVIDEO_VERIFY_SOFT_FAIL_MAX_ERRORS", None)
            out = v.verify_frame(self.d, self.logger)
        self.assertEqual(out, self.sheet)
        self.assertEqual(claude.call_count, 1)
        vis.assert_called_once()

        # Case B: round 1 stalls with 0 edits, visual gate FAIL → hands off to visual fix on round 2
        visual_fail = "── visual gate (snapshot + pixels) ──\nframe-05.png FAIL: empty frame\nVISUAL_GATE: FAIL\n"
        calls = []

        def worker_round2_fixes(project_dir, prompt, logger, label, max_output=None):
            calls.append(prompt)
            if len(calls) == 2:
                with open(os.path.join(project_dir, "compositions", "frames", "05-price.html"), "a") as f:
                    f.write("<!-- visual fix -->\n")
            return 0

        with mock.patch.dict(os.environ, {"HTMLVIDEO_VERIFY_FIX_ROUNDS": "3"}, clear=False), \
             mock.patch.object(v, "_run_verify", side_effect=[
                 (1, scan),
                 (0, "GATE: PASS ✓\nVISUAL_GATE: PASS\n"),
             ]), \
             mock.patch.object(v, "_run_fix_worker", side_effect=worker_round2_fixes), \
             mock.patch.object(v, "_run_visual_only", return_value=(1, visual_fail)):
            out = v.verify_frame(self.d, self.logger)
        self.assertEqual(out, self.sheet)
        self.assertEqual(len(calls), 2)
        self.assertIn("VISUAL_GATE: FAIL", calls[1])


class VerifyPixelsGhostBorderAndPortraitTest(unittest.TestCase):
    def test_ghost_border_only_card_fails_and_real_content_passes(self):
        import importlib.util
        from PIL import Image, ImageDraw

        spec = importlib.util.spec_from_file_location("verify_pixels", "/app/scripts/verify-pixels.py")
        vp = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(vp)

        d = tempfile.mkdtemp(prefix="vp-ghost-")
        self.addCleanup(shutil.rmtree, d, True)

        # Portrait 1080x1920 top-stepper-center-card: #stage-card is (0.06..0.94, 0.175..0.795)
        # 1) Ghost-border-only inner box (1px faint border + soft shadow, NO ink text)
        ghost_path = os.path.join(d, "frame-00-at-3.0s.png")
        img = Image.new("RGB", (1080, 1920), (250, 249, 245))
        draw = ImageDraw.Draw(img)
        # Draw a faint light-gray ghost border inside the portrait stage card (dist ~38 > 25, < 75)
        draw.rectangle([180, 500, 900, 1200], outline=(218, 217, 213), width=4)
        img.save(ghost_path)
        res_ghost = vp.analyze(ghost_path, stage_layout="top-stepper-center-card")
        fail_msgs = [msg for sev, msg in res_ghost["findings"] if sev == "FAIL"]
        self.assertTrue(
            any("ghost border only" in m or "empty #stage-card" in m for m in fail_msgs),
            f"expected ghost border FAIL, got {res_ghost['findings']}",
        )

        # 2) Same card with dark ink text/icon block inside -> PASS
        good_path = os.path.join(d, "frame-01-at-5.0s.png")
        draw.rectangle([300, 750, 780, 900], fill=(20, 20, 19))
        img.save(good_path)
        res_good = vp.analyze(good_path, stage_layout="top-stepper-center-card")
        good_fails = [msg for sev, msg in res_good["findings"] if sev == "FAIL"]
        self.assertEqual(good_fails, [], f"expected PASS, got {good_fails}")

        # 3) Real 6b0edeb03d0a3331 F9 snapshot regression (if present on disk)
        real_f9 = "/app/videos/2026-12-01/userclm17956083283637832/6b0edeb03d0a3331/snapshots/frame-08-at-83.504s.png"
        if os.path.isfile(real_f9):
            res_f9 = vp.analyze(real_f9, stage_layout="left-rail-right-card")
            f9_fails = [msg for sev, msg in res_f9["findings"] if sev == "FAIL"]
            self.assertTrue(any("ghost border only" in m for m in f9_fails), f9_fails)


if __name__ == "__main__":
    unittest.main()
