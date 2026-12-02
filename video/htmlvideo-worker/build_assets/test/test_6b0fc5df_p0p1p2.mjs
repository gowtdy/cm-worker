#!/usr/bin/env node
/**
 * Targeted regression suite for 6b0fc5df P0/P1/P2 fixes:
 * - P0-2: fonts.mjs orphan primary font promotion/mapping + rollback switch
 * - P0-2: verify-report.mjs sourceFile fallback (no `?` filename on reused check.lint)
 * - P0-3: frame-selfcheck.mjs array tl.set([...]) + 0.55 boundary regex
 * - P2-1: frame-packets-core.mjs isHairline done vs active separation + capsule compat
 * - P2-2: frame-selfcheck.mjs off_palette_color (#5db872) + FRAME_SELFCHECK_PALETTE=0
 * - P2-2: captions.mjs real 6b0fc5df audio_meta.json alignment + tail punctuation cleanup
 */

import assert from "node:assert";
import { spawnSync } from "node:child_process";
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync, copyFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { planFile, parseFrameFamilies } from "../scripts/lib/fonts.mjs";
import * as core from "../skills/hyperframes-core/scripts/lib/frame-packets-core.mjs";

const ROOT = "/app";
const SELFCHECK = join(ROOT, "scripts", "frame-selfcheck.mjs");

// 1. P0-2: fonts.mjs orphan primary promotion & category mapping
{
  const frameMd = `---
typography:
  body: { fontFamily: "Inter", cqw: 1.5 }
  display: { fontFamily: "EB Garamond", cqw: 7.3 }
  kicker: { fontFamily: "JetBrains Mono", cqw: 1.46 }
---`;
  const frameFamilies = parseFrameFamilies(frameMd);
  const aliases = { keys: new Set(["inter", "eb garamond", "jetbrains mono"]) };

  // Case A: primary orphan with valid ramp fallback ("Space Grotesk", "Inter", sans-serif)
  const htmlA = `<template><style>.hero { font-family: "Space Grotesk", "Inter", sans-serif; }</style><div id="root"></div></template>`;
  const resA = planFile(htmlA, { frameFamilies, aliases, prune: true, prunePrimary: true });
  assert.deepStrictEqual(resA.unresolved, [], "Space Grotesk with Inter fallback must resolve cleanly");
  assert.ok(resA.dropped.includes("space grotesk"), "must record space grotesk as dropped");
  assert.ok(resA.html.includes('font-family: "Inter", sans-serif;'), `unexpected html: ${resA.html}`);

  // Case B: primary orphan with generic-only fallback ("Space Grotesk", sans-serif)
  const htmlB = `<template><style>.hero { font-family: "Space Grotesk", sans-serif; } .code { font-family: "Fira Code", monospace; }</style><div id="root"></div></template>`;
  const resB = planFile(htmlB, { frameFamilies, aliases, prune: true, prunePrimary: true });
  assert.deepStrictEqual(resB.unresolved, [], "orphan primary with generic fallback must map to frame.md family");
  assert.ok(resB.html.includes('font-family: "Inter", sans-serif;'), resB.html);
  assert.ok(resB.html.includes('font-family: "JetBrains Mono", monospace;'), resB.html);

  // Case C: rollback prunePrimary: false preserves unresolved primary
  const resC = planFile(htmlA, { frameFamilies, aliases, prune: true, prunePrimary: false });
  assert.deepStrictEqual(resC.unresolved, ["space grotesk"]);
}

// 2. P0-2: verify-report.mjs handles f.sourceFile without falling back to "?"
{
  const vrSrc = readFileSync(join(ROOT, "scripts", "verify-report.mjs"), "utf8");
  assert.ok(
    vrSrc.includes("f.file || f.sourceFile"),
    "verify-report.mjs must read f.sourceFile from reused checkJson.lint.findings",
  );
}

// 3. P0-3 & P2-2: frame-selfcheck.mjs array tl.set([...]), 0.55 regex, and off_palette_color
{
  const dir = mkdtempSync(join(tmpdir(), "sc-6b0fc5df-"));
  try {
    mkdirSync(join(dir, "compositions", "frames"), { recursive: true });
    writeFileSync(
      join(dir, "frame.md"),
      `---
colors:
  ink: "#141413"
  cream: "#FAF9F5"
  tile: "#EFE9DE"
  coral: "#CC785C"
typography:
  body: { fontFamily: "Inter", cqw: 1.5 }
---
`,
    );
    // Array tl.set + immediateRender: false (07#2 regression)
    const fArray = join(dir, "compositions", "frames", "07-array.html");
    writeFileSync(
      fArray,
      `<template>
<div id="root" data-composition-id="07-array" data-width="1080" data-height="1920" data-duration="7.21">
  <div class="clip bg" data-start="0" data-duration="7.21" data-track-index="0"></div>
  <div class="clip hero" data-start="0" data-duration="7.21" data-track-index="1">
    <div id="s7-minutes">Minutes</div>
    <div id="s7-notdays">not days</div>
  </div>
</div>
<style>
#root { position: relative; width: 100cqw; height: 100cqh; overflow: hidden; font-family: "Inter", sans-serif; color: #141413; }
.bg { position: absolute; inset: 0; background: #FAF9F5; }
.hero { position: absolute; inset: 0; display: flex; flex-direction: column; align-items: center; justify-content: center; }
</style>
<script src="https://cdn.jsdelivr.net/npm/gsap@3.14.2/dist/gsap.min.js"></script>
<script>
const tl = gsap.timeline({ paused: true });
window.__timelines = window.__timelines || {};
window.__timelines["07-array"] = tl;
tl.set(["#s7-minutes", "#s7-notdays"], { autoAlpha: 0 }, 0);
tl.fromTo("#s7-minutes", { autoAlpha: 0 }, { autoAlpha: 1, duration: 0.5, immediateRender: false }, 0.35);
tl.fromTo("#s7-notdays", { autoAlpha: 0 }, { autoAlpha: 1, duration: 0.5, immediateRender: false }, 1.9);
</script>
</template>`,
    );
    const rArr = spawnSync("node", [SELFCHECK, fArray], { encoding: "utf8" });
    assert.strictEqual(rArr.status, 0, `array tl.set must pass selfcheck:\n${rArr.stdout}${rArr.stderr}`);

    // Clean exit 1 -> 0 with non-0 fractional fromTo elsewhere (0.55 must NOT be treated as 0)
    const fExit = join(dir, "compositions", "frames", "03-exit.html");
    writeFileSync(
      fExit,
      `<template>
<div id="root" data-composition-id="03-exit" data-width="1080" data-height="1920" data-duration="6">
  <div class="clip bg" data-start="0" data-duration="6" data-track-index="0"></div>
  <div class="clip hero" data-start="0" data-duration="6" data-track-index="1"><div class="badge">Ready</div></div>
</div>
<style>
#root { position: relative; width: 100cqw; height: 100cqh; overflow: hidden; font-family: "Inter", sans-serif; color: #141413; }
.bg { position: absolute; inset: 0; background: #FAF9F5; }
.hero { position: absolute; inset: 0; }
</style>
<script src="https://cdn.jsdelivr.net/npm/gsap@3.14.2/dist/gsap.min.js"></script>
<script>
const tl = gsap.timeline({ paused: true });
window.__timelines = window.__timelines || {};
window.__timelines["03-exit"] = tl;
tl.fromTo(".badge", { autoAlpha: 1 }, { autoAlpha: 0, duration: 0.4 }, 2.0);
</script>
</template>`,
    );
    const rExit = spawnSync("node", [SELFCHECK, fExit], { encoding: "utf8" });
    assert.strictEqual(rExit.status, 0, `clean 1->0 exit must pass:\n${rExit.stdout}${rExit.stderr}`);

    // Off-palette bright green #5db872 fails by default, warns when FRAME_SELFCHECK_PALETTE=0
    const fGreen = join(dir, "compositions", "frames", "06-green.html");
    writeFileSync(
      fGreen,
      readFileSync(fArray, "utf8").replace("07-array", "06-green").replace("07-array", "06-green").replace(
        ".hero {",
        ".badge-ok { background: #5db872; }\n.hero {",
      ),
    );
    const rGreen = spawnSync("node", [SELFCHECK, fGreen], { encoding: "utf8" });
    assert.strictEqual(rGreen.status, 1, "vivid off-palette #5db872 must fail selfcheck");
    assert.ok(`${rGreen.stdout}${rGreen.stderr}`.includes("off_palette_color"));

    const rGreenOff = spawnSync("node", [SELFCHECK, fGreen], {
      encoding: "utf8",
      env: { ...process.env, FRAME_SELFCHECK_PALETTE: "0" },
    });
    assert.strictEqual(rGreenOff.status, 0, "FRAME_SELFCHECK_PALETTE=0 must downgrade to WARN");
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
}

// 4. P2-1: frame-packets-core.mjs isHairline vs capsule CSS rules via buildSkeletons
{
  const runSk = (frameMd, canvas) => {
    const d = mkdtempSync(join(tmpdir(), "sk-6b0fc5df-"));
    try {
      writeFileSync(join(d, "frame.md"), frameMd);
      const sb = `---\nformat: ${canvas.width}x${canvas.height}\n---\n\n## Shared stage spec\nlayout: top-stepper-center-card\ntitle: Caluma Studio\nslots: 01 Paste | 02 Choose | 03 Export\nF5: [done:coral, active:coral, dim]\n\n## Frame 5 — Step\n- duration: 8s\n- src: compositions/frames/05-step.html\nScene 1 (0.0–8.0s): test\n`;
      const frames = core.splitFrames(sb).map((f) => ({ ...f, frameId: core.frameId(f) }));
      const written = core.buildSkeletons({ projectDir: d, frames, canvas, rich: true, storyboard: sb });
      return readFileSync(written[0].path, "utf8");
    } finally {
      rmSync(d, { recursive: true, force: true });
    }
  };
  const skH = runSk(
    `---\ncolors:\n  ink: "#141413"\n  cream: "#FAF9F5"\n  tile: "#EFE9DE"\n  coral: "#CC785C"\n---\n`,
    { width: 1080, height: 1920 },
  );
  assert.ok(skH.includes('.hf-stage-slot[data-accent="coral"][data-state="active"]'), "hairline active rule missing");
  assert.ok(
    skH.includes('.hf-stage-slot[data-accent="coral"][data-state="done"] { background: #EFE9DE; border-color: #CC785C;'),
    "hairline done tinted rule missing",
  );

  const skC = runSk(
    `---\ncolors:\n  ink: "#1A1A1A"\n  cream: "#F5F5F0"\n  outline: "#1E1E1E"\n  coral: "#E85D4E"\n---\n`,
    { width: 1920, height: 1080 },
  );
  assert.ok(
    skC.includes('.hf-stage-slot[data-accent="coral"]:not([data-state="dim"])'),
    "capsule neobrutal rule must stay backward-compatible",
  );
}

// 5. P2-2: Real 6b0fc5df captions build regression (0 ASR errors + 0 trailing em-dash/semicolon)
const realRun = "/app/videos/2026-12-02/userclm17956083283637832/6b0fc5df588c5ae7";
if (existsSync(join(realRun, "audio_meta.json")) && existsSync(join(realRun, "STORYBOARD.md"))) {
  const work = mkdtempSync(join(tmpdir(), "cap-6b0fc5df-"));
  try {
    copyFileSync(join(realRun, "audio_meta.json"), join(work, "audio_meta.json"));
    copyFileSync(join(realRun, "STORYBOARD.md"), join(work, "STORYBOARD.md"));
    copyFileSync(join(realRun, "frame.md"), join(work, "frame.md"));
    const outJson = join(work, "caption_groups.json");
    const r = spawnSync(
      "node",
      [join(ROOT, "scripts", "captions.mjs"), "build", "--videodir", work, "--out", outJson],
      { encoding: "utf8" },
    );
    assert.strictEqual(r.status, 0, r.stderr);
    const data = JSON.parse(readFileSync(outJson, "utf8"));
    for (const g of data.groups) {
      assert.ok(!/[—–;]\s*$/u.test(g.text), `dangling tail punct in group ${g.id}: ${g.text}`);
    }
    const all = data.groups.map((g) => g.text).join(" ");
    assert.ok(all.includes("Caluma Studio") && !all.includes("Columa") && !all.includes("Kaluma"));
    assert.ok(all.includes("16:9 or 9:16") && !all.includes("16 .9"));
    assert.ok(all.includes("plain text") && !all.includes("Plame"));
    assert.ok(all.includes("coral accent") && !all.includes("choral"));
  } finally {
    rmSync(work, { recursive: true, force: true });
  }
}

console.log("6b0fc5df P0/P1/P2 JS regression suite OK");
