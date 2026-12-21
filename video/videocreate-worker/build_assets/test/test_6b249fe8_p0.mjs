#!/usr/bin/env node
/**
 * Regression tests for 6b249fe8 P0-1 ~ P0-5 (JS side):
 *   node --test /app/test/test_6b249fe8_p0.mjs
 */
import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { spawnSync } from "node:child_process";

import {
  frameStartTimes,
  frameTimeRanges,
  parseCheckJson,
  isBlockingCanvasOverflow,
  splitCanvasOverflow,
  splitEscapedContainer,
  selectErrorsForReport,
} from "../scripts/lib/verify-check-parse.mjs";

const SELFCHECK = "/app/scripts/frame-selfcheck.mjs";

test("P0-2: isBlockingCanvasOverflow exempts 100% horizontally off-canvas pan stations but blocks edge clips & vertical overflow", () => {
  // Real 6b249fe8 F3 spatial-pan-stations off-screen left & right elements
  const offLeft = {
    code: "canvas_overflow",
    selector: "p.f031893-year-sub",
    time: 44.9,
    rect: { left: -800, top: 614, width: 544, height: 49 }, // right = -256 <= 0
  };
  const offRight = {
    code: "canvas_overflow",
    selector: "div.f031893-kicker",
    time: 44.9,
    rect: { left: 2475, top: 308, width: 170, height: 37 }, // left = 2475 >= 1920
  };
  const exactRightEdge = {
    code: "canvas_overflow",
    selector: "div.slide-next",
    time: 44.9,
    rect: { left: 1920, top: 300, width: 400, height: 60 }, // left === 1920
  };
  const exactLeftEdge = {
    code: "canvas_overflow",
    selector: "div.slide-prev",
    time: 44.9,
    rect: { left: -400, top: 300, width: 400, height: 60 }, // right === 0
  };
  assert.equal(isBlockingCanvasOverflow(offLeft, [], { width: 1920, height: 1080 }), false);
  assert.equal(isBlockingCanvasOverflow(offRight, [], { width: 1920, height: 1080 }), false);
  assert.equal(isBlockingCanvasOverflow(exactRightEdge, [], { width: 1920, height: 1080 }), false);
  assert.equal(isBlockingCanvasOverflow(exactLeftEdge, [], { width: 1920, height: 1080 }), false);

  // Real edge-straddling clips and vertical top overflow MUST stay blocking
  const straddleRight = {
    code: "canvas_overflow",
    selector: "span.tail",
    time: 10.0,
    rect: { left: 1761, top: 435, right: 2032, bottom: 541, width: 271, height: 106 },
  };
  const straddleLeft = {
    code: "canvas_overflow",
    selector: "span.head",
    time: 10.0,
    rect: { left: -60, top: 435, width: 260, height: 60 },
  };
  const topOverflow = {
    code: "canvas_overflow",
    selector: "span.kicker",
    time: 134.6,
    rect: { left: 200, top: -62, width: 320, height: 40 }, // completely above top edge, horizontally on-screen!
  };
  assert.equal(isBlockingCanvasOverflow(straddleRight, [], { width: 1920, height: 1080 }), true);
  assert.equal(isBlockingCanvasOverflow(straddleLeft, [], { width: 1920, height: 1080 }), true);
  assert.equal(isBlockingCanvasOverflow(topOverflow, [], { width: 1920, height: 1080 }), true);
});

test("P0-2: splitCanvasOverflow unconditionally overrides raw CLI allow-overflow fixHint and tags safeFixHint", () => {
  const cliInfo = {
    mark: "ℹ",
    code: "canvas_overflow",
    selector: "span.tail",
    file: "compositions/frames/07-breadth-of-study.html",
    time: 134.6,
    rect: { left: 200, top: -62, width: 320, height: 40 },
    fixHint: "Move the text inward, reduce its size, or mark intentional off-canvas animation with data-layout-allow-overflow.",
  };
  const { promoted, kept } = splitCanvasOverflow([cliInfo], [], { width: 1920, height: 1080 });
  assert.equal(kept.length, 0);
  assert.equal(promoted.length, 1);
  assert.equal(promoted[0].safeFixHint, true);
  assert.match(promoted[0].fixHint, /NEVER add data-layout-allow-overflow/);
  assert.match(promoted[0].fixHint, /bottom 17% caption band/);
  assert.doesNotMatch(promoted[0].fixHint, /mark intentional off-canvas animation/);

  const esc = splitEscapedContainer([{
    mark: "⚠",
    code: "escaped_container",
    selector: "div.pill",
    container: "#stage-card",
    file: "compositions/frames/02.html",
    time: 10.0,
  }], []);
  assert.equal(esc.promoted.length, 1);
  assert.equal(esc.promoted[0].safeFixHint, true);
});

test("P0-3: frameTimeRanges + parseCheckJson remap misattributed cross-frame selectors by timestamp and DOM in overlap windows", () => {
  const indexHtml = [
    '<div id="el-01" class="scene" data-composition-src="compositions/frames/01-worth-remembering.html" data-start="0" data-duration="12.029"></div>',
    '<div id="el-02" class="scene" data-composition-src="compositions/frames/02-the-thesis.html" data-start="11.529" data-duration="20.294"></div>',
    '<div id="el-07" class="scene" data-composition-src="compositions/frames/07-breadth-of-study.html" data-start="131.800" data-duration="32.510"></div>',
    '<div id="el-09" class="scene" data-composition-src="compositions/frames/09-the-four-words.html" data-start="185.780" data-duration="19.410"></div>',
  ].join("\n");
  const ranges = frameTimeRanges(indexHtml);
  const starts = frameStartTimes(indexHtml);
  assert.equal(ranges.length, 4);
  assert.equal(ranges[0].file, "compositions/frames/01-worth-remembering.html");
  assert.ok(Math.abs(ranges[2].end - 164.31) < 1e-6);

  const checkJson = {
    layout: {
      findings: [
        // Real 6b249fe8 bug 1: F9 span.spike misattributed to F1
        {
          code: "content_overlap",
          severity: "error",
          selector: "span.spike",
          containerSelector: "span.m-part",
          firstSeen: 192.8,
          lastSeen: 204.9,
          sourceFile: "/proj/compositions/frames/01-worth-remembering.html",
          message: "Two text blocks overlap.",
        },
        // Real 6b249fe8 bug 2: F7 span.spike canvas_overflow misattributed to F1
        {
          code: "canvas_overflow",
          severity: "info",
          selector: "span.spike",
          time: 134.6,
          rect: { left: 200, top: -62, width: 23, height: 37 },
          sourceFile: "/proj/compositions/frames/01-worth-remembering.html",
          message: "Text extends outside the composition canvas.",
        },
        // Legitimate F1 error inside F1's own window — must stay on F1
        {
          code: "content_overlap",
          severity: "error",
          selector: "span.spike",
          containerSelector: "div.meet-row",
          time: 4.5,
          sourceFile: "/proj/compositions/frames/01-worth-remembering.html",
          message: "Two text blocks overlap.",
        },
        // Transition overlap window between F1 [0, 12.029] and F2 [11.529, 31.823] at t=11.8s:
        // misattributed to F9, must disambiguate to F2 via DOM token `.thesis-line`
        {
          code: "content_overlap",
          severity: "error",
          selector: "div.thesis-line",
          containerSelector: "div.sub",
          time: 11.8,
          sourceFile: "/proj/compositions/frames/09-the-four-words.html",
          message: "Two text blocks overlap.",
        },
      ],
    },
  };
  const frameHtmlByFile = new Map([
    ["compositions/frames/01-worth-remembering.html", '<template><div class="meet-row"><span class="spike">*</span></div></template>'],
    ["compositions/frames/02-the-thesis.html", '<template><div class="thesis-line">Thesis</div></template>'],
  ]);
  const parsed = parseCheckJson(checkJson, {
    root: "/proj",
    frameStarts: starts,
    frameRanges: ranges,
    frameHtmlByFile,
  });
  assert.equal(parsed.errors[0].file, "compositions/frames/09-the-four-words.html");
  assert.match(parsed.errors[0].msg, /\(frame t=7\.0-19\.1s\)/);
  assert.equal(parsed.infos[0].file, "compositions/frames/07-breadth-of-study.html");
  assert.match(parsed.infos[0].msg, /\(frame t=2\.8s\)/);
  assert.equal(parsed.errors[1].file, "compositions/frames/01-worth-remembering.html");
  assert.equal(parsed.errors[2].file, "compositions/frames/02-the-thesis.html");
});

test("P0-4: selectErrorsForReport collapses caption-word duplicates and guarantees per-file floor beyond top-20", () => {
  const errors = [];
  // F9: 9 caption-word duplicates on #nine-w3
  for (let i = 0; i < 9; i++) {
    errors.push({
      mark: "✗",
      section: "Layout",
      code: "content_overlap",
      file: "compositions/frames/09-the-four-words.html",
      selector: "#nine-w3",
      container: `#caption-word-42-${i}`,
      msg: `#nine-w3 overlaps #caption-word-42-${i} — overlap`,
    });
  }
  // F3: 25 distinct errors (would have pushed later frames past 20)
  for (let i = 0; i < 25; i++) {
    errors.push({
      mark: "✗",
      section: "Layout",
      code: "canvas_overflow",
      file: "compositions/frames/03-1893.html",
      selector: `div.item-${i}`,
      msg: `div.item-${i} — overflow`,
    });
  }
  // F4 & F7: 2 errors each at the tail
  for (const f of ["compositions/frames/04-hill.html", "compositions/frames/07-breadth.html"]) {
    for (let i = 0; i < 2; i++) {
      errors.push({
        mark: "✗",
        section: "Layout",
        code: "canvas_overflow",
        file: f,
        selector: `span.top-${i}`,
        msg: `span.top-${i} — overflow`,
      });
    }
  }
  const res = selectErrorsForReport(errors, { maxTotal: 20, minPerFile: 5 });
  // F9's 9 caption rows collapsed into 1 with ×9 tag
  const f9 = res.items.filter((e) => e.file.includes("09-the-four-words"));
  assert.equal(f9.length, 1);
  assert.match(f9[0].msg, /×9 caption words/);
  // F4 and F7 MUST be present despite F3 having 25 errors ahead of them
  assert.equal(res.items.filter((e) => e.file.includes("04-hill")).length, 2);
  assert.equal(res.items.filter((e) => e.file.includes("07-breadth")).length, 2);
  assert.equal(res.items.length, 20);
  assert.equal(res.omitted, 10); // 1 + 25 + 2 + 2 = 30 collapsed, 20 shown -> 10 omitted
});

test("P0-5: frame-selfcheck catches gsap_fullscreen_overlay_starts_visible (both set/to and .from) and passes once opacity: 0 is set", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "sc-overlay-"));
  try {
    const baseFrame = (extraCss, scriptBody) => `<template>
<div id="root" data-composition-id="05-overlay" data-width="1920" data-height="1080" data-duration="12">
  <div class="clip bg" data-start="0" data-duration="12" data-track-index="0"></div>
  <div class="clip stage" data-start="0" data-duration="12" data-track-index="1">
    <div class="luojia-tilemac"></div>
  </div>
</div>
<style>
  #root { position: relative; width: 100cqw; height: 100cqh; overflow: hidden; }
  #root .clip { position: absolute; inset: 0; }
  #root .bg { background-color: #FAF9F5; }
  .luojia-tilemac {
    position: absolute;
    inset: 0;
    ${extraCss}
    background-color: #CC785C;
  }
</style>
<script>
window.__timelines = window.__timelines || {};
const tl = gsap.timeline({ paused: true });
window.__timelines["05-overlay"] = tl;
${scriptBody}
</script>
</template>`;

    const runSelfcheck = (html) => {
      const p = path.join(dir, "05-overlay.html");
      fs.writeFileSync(p, html, "utf8");
      return spawnSync("node", [SELFCHECK, p], { encoding: "utf8" });
    };

    // 1) F5 exact failure pattern: tl.set(tilemac, { autoAlpha: 1 }, 0) + tl.to(tilemac, { autoAlpha: 0 }, 9.8) without CSS opacity: 0
    const rFail = runSelfcheck(baseFrame("", `
const tilemac = document.querySelector(".luojia-tilemac");
tl.set(tilemac, { autoAlpha: 1 }, 0);
tl.to(tilemac, { autoAlpha: 0, duration: 1.2 }, 9.8);
`));
    assert.equal(rFail.status, 1, rFail.stdout + rFail.stderr);
    assert.match(rFail.stderr, /gsap_fullscreen_overlay_starts_visible/);

    // 2) Fixed with CSS opacity: 0 -> PASS
    const rPass = runSelfcheck(baseFrame("opacity: 0;", `
const tilemac = document.querySelector(".luojia-tilemac");
tl.set(tilemac, { autoAlpha: 1 }, 0);
tl.to(tilemac, { autoAlpha: 0, duration: 1.2 }, 9.8);
`));
    assert.equal(rPass.status, 0, rPass.stdout + rPass.stderr);

    // 3) .from() overlay without CSS initial hide -> FAIL
    const rFrom = runSelfcheck(baseFrame("", `
tl.from(".luojia-tilemac", { opacity: 0, duration: 0.6 }, 2.0);
`));
    assert.equal(rFrom.status, 1, rFrom.stdout + rFrom.stderr);
    assert.match(rFrom.stderr, /gsap_fullscreen_overlay_starts_visible/);
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});
