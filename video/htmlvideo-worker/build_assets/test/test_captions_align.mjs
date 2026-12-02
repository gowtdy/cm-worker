#!/usr/bin/env node
import assert from "node:assert";
import { cpSync, existsSync, mkdtempSync, readFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";

import { alignWordsToScript } from "../scripts/captions.mjs";

const ROOT = resolve(fileURLToPath(new URL("..", import.meta.url)));
const REAL_TASK_DIR = join(ROOT, "videos", "2026-12-01", "userclm17956083283637832", "6b0edeb03d0a3331");

// 1. Unit tests for alignWordsToScript (1:1 sub, N:1 merge, 1:N split, <60% fallback)
{
  const asr = [
    { text: "Hit", start: 0.0, end: 0.2 },
    { text: "export", start: 0.2, end: 0.5 },
    { text: "in", start: 0.5, end: 0.6 },
    { text: "16", start: 0.6, end: 0.9 },
    { text: ".9", start: 0.9, end: 1.2 },
    { text: "or", start: 1.2, end: 1.3 },
    { text: "9", start: 1.3, end: 1.5 },
    { text: ".16.", start: 1.5, end: 1.9 },
    { text: "on", start: 2.0, end: 2.2 },
    { text: "-brand", start: 2.2, end: 2.6 },
    { text: "Columa", start: 2.7, end: 3.1 },
    { text: "Studio.", start: 3.1, end: 3.6 },
  ];
  const script = "Hit export in 16:9 or 9:16 — on-brand Caluma Studio.";
  const out = alignWordsToScript(asr, script);
  assert.deepStrictEqual(
    out.map((w) => w.text),
    ["Hit", "export", "in", "16:9", "or", "9:16 —", "on-brand", "Caluma", "Studio."],
  );
  // N:1 merged timestamps preserve outer bounds
  assert.strictEqual(out[3].start, 0.6);
  assert.strictEqual(out[3].end, 1.2);
  assert.strictEqual(out[5].start, 1.3);
  assert.strictEqual(out[5].end, 1.9);
  assert.strictEqual(out[6].start, 2.0);
  assert.strictEqual(out[6].end, 2.6);
  assert.strictEqual(out[7].start, 2.7);
  assert.strictEqual(out[7].end, 3.1);

  // 1:N proportional split (fused ASR word -> 2 script words)
  const fused = [
    { text: "launchday", start: 1.0, end: 2.0 },
    { text: "ready.", start: 2.0, end: 2.5 },
  ];
  const splitOut = alignWordsToScript(fused, "launch day ready.");
  assert.deepStrictEqual(splitOut.map((w) => w.text), ["launch", "day", "ready."]);
  assert.strictEqual(splitOut[0].start, 1.0);
  assert.ok(splitOut[0].end > 1.5 && splitOut[0].end < 1.8, "proportional split by char len");
  assert.strictEqual(splitOut[1].end, 2.0);

  // <60% coverage falls back to cleaned ASR words (hyphen cleanup preserved)
  const mismatch = [
    { text: "completely", start: 0.0, end: 0.4 },
    { text: "unrelated", start: 0.4, end: 0.8 },
    { text: "on", start: 0.8, end: 1.0 },
    { text: "-brand", start: 1.0, end: 1.4 },
    { text: "speech", start: 1.4, end: 1.9 },
  ];
  const fb = alignWordsToScript(mismatch, "alpha beta gamma delta epsilon");
  assert.deepStrictEqual(fb.map((w) => w.text), ["completely", "unrelated", "on-brand", "speech"]);
}

// 2. End-to-end regression on real 6b0edeb03d0a3331 STORYBOARD.md + audio_meta.json
if (existsSync(join(REAL_TASK_DIR, "STORYBOARD.md")) && existsSync(join(REAL_TASK_DIR, "audio_meta.json"))) {
  const work = mkdtempSync(join(tmpdir(), "captions-6b0edeb0-"));
  try {
    for (const f of ["STORYBOARD.md", "audio_meta.json", "frame.md"]) {
      if (existsSync(join(REAL_TASK_DIR, f))) {
        cpSync(join(REAL_TASK_DIR, f), join(work, f));
      }
    }
    const outJson = join(work, "caption_groups.json");
    const r = spawnSync(
      "node",
      [join(ROOT, "scripts", "captions.mjs"), "build", "--videodir", work, "--out", outJson],
      { encoding: "utf8", env: { ...process.env, HTMLVIDEO_CAPTIONS_ALIGN_SCRIPT: "1" } },
    );
    assert.strictEqual(r.status, 0, r.stderr);
    const data = JSON.parse(readFileSync(outJson, "utf8"));
    const fullText = data.groups.map((g) => g.text).join(" ");
    assert.ok(fullText.includes("Caluma Studio"), "must fix Columa Studio -> Caluma Studio");
    assert.ok(fullText.includes("what you already have"), "must fix we -> you");
    assert.ok(fullText.includes("changelog,"), "must merge change log -> changelog,");
    assert.ok(fullText.includes("on-brand"), "must merge on -brand -> on-brand");
    assert.ok(fullText.includes("16:9"), "must merge 16 .9 -> 16:9");
    assert.ok(fullText.includes("9:16"), "must merge 9 .16 -> 9:16");
    assert.ok(!fullText.includes("Columa"), "must not contain Columa");
    assert.ok(!fullText.includes("on -brand"), "must not contain on -brand");
    assert.ok(!fullText.includes("16 .9"), "must not contain 16 .9");
    assert.ok(!fullText.includes("9 .16"), "must not contain 9 .16");
    assert.ok(!fullText.includes("No editing."), "must fix fragmented 'No editing.' sentence break");

    // Rollback switch HTMLVIDEO_CAPTIONS_ALIGN_SCRIPT=0 restores raw ASR stream
    const outRaw = join(work, "caption_groups_raw.json");
    const rOff = spawnSync(
      "node",
      [join(ROOT, "scripts", "captions.mjs"), "build", "--videodir", work, "--out", outRaw],
      { encoding: "utf8", env: { ...process.env, HTMLVIDEO_CAPTIONS_ALIGN_SCRIPT: "0" } },
    );
    assert.strictEqual(rOff.status, 0, rOff.stderr);
    const rawData = JSON.parse(readFileSync(outRaw, "utf8"));
    const rawText = rawData.groups.map((g) => g.text).join(" ");
    assert.ok(rawText.includes("Columa Studio"), "align=0 rollback should emit raw ASR text");
  } finally {
    rmSync(work, { recursive: true, force: true });
  }
}

// 4. P2-2 (6b0fc5df): cleanGroupTailWord strips dangling em-dash and semicolon at group ends
{
  const { cleanGroupTailWord } = await import("../scripts/captions.mjs");
  assert.strictEqual(cleanGroupTailWord("9:16 —"), "9:16");
  assert.strictEqual(cleanGroupTailWord("plugins;"), "plugins");
  assert.strictEqual(cleanGroupTailWord("editors;"), "editors");
  assert.strictEqual(cleanGroupTailWord("day —"), "day");
  assert.strictEqual(cleanGroupTailWord("minutes."), "minutes.");
  assert.strictEqual(cleanGroupTailWord("timeline?"), "timeline?");
  assert.strictEqual(cleanGroupTailWord("—"), "—");
}

console.log("captions script alignment OK");
