#!/usr/bin/env node
/**
 * verify-all.mjs — two-gate verify loop for /aiflow-verify-frame.
 *
 * Two phases, selected with --phase all|prepare|verify (default all):
 *
 *   prepare — once at the start of each verify session. Every step is
 *      idempotent. Exit 0 means ready; exit 2 is a blocker (never 1):
 *      1. known-failure autofix
 *      2. font-imports — idempotent marked @import / brand @font-face.
 *         Non-fatal. Skipped when HTMLVIDEO_FONT_IMPORTS is 0/false/off/no.
 *      3. transitions inject — idempotent `inject` (strips any prior stamp
 *         first).
 *
 *   verify — the part the fix loop reruns. Two gates, in order, never split
 *      into per-stage model rounds:
 *      1. mechanical gate — verify-report (lint + check + structural +
 *         transitions) is the single diagnosis. Its output is teed verbatim.
 *         Non-zero returns immediately: no snapshot, no VISUAL_GATE line.
 *      2. visual gate — only after mechanical exit 0: frame-midpoints →
 *         snapshot → verify-pixels. Prints VISUAL_GATE: PASS or FAIL.
 *
 *   all (default) — prepare, then verify. A prepare exit 2 stops before verify.
 *
 * Usage:
 *   node /app/scripts/verify-all.mjs --videodir /abs/project
 *   node /app/scripts/verify-all.mjs --videodir /abs/project --phase prepare
 *   node /app/scripts/verify-all.mjs --videodir /abs/project --phase verify
 *
 * Exit codes:
 *   prepare: 0 = ready, 2 = blocker
 *   verify / all:
 *     0 = mechanical pass + visual pass (snapshot written, pixels clean)
 *     1 = findings to fix (mechanical report exit 1, or pixels FAIL) -> fix & rerun
 *     2 = infrastructure / project blocker -> surface and stop
 *   A mechanical FAIL does not open the visual gate (no snapshot, no VISUAL_GATE).
 *
 * Runs every child with cwd = videodir (never trusts the caller's shell cwd).
 * Mutates: prepare: autofix + font-imports + transitions inject;
 *          verify: snapshot only, and only after the mechanical gate passes.
 */

import { spawn, spawnSync } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { KNOWN_FAILURES } from "./known-failures.mjs";

// Align diagnostic (check/snapshot) page.goto budget with render's 60s default.
// Long compositions (e.g. 18+ frames / ~270s) spend ~6.3s in DOMContentLoaded
// GSAP timeline priming + ~4.5s under SwiftShader, exceeding the CLI's 10s default.
if (!process.env.PRODUCER_PAGE_NAVIGATION_TIMEOUT_MS) {
  process.env.PRODUCER_PAGE_NAVIGATION_TIMEOUT_MS = "60000";
}

const argv = process.argv.slice(2);
const vi = argv.indexOf("--videodir");
const videodir = vi >= 0 && argv[vi + 1] ? path.resolve(argv[vi + 1]) : null;
if (!videodir) {
  console.error("verify-all.mjs: --videodir <dir> is required");
  process.exit(2);
}

const pi = argv.indexOf("--phase");
const phase = pi >= 0 && argv[pi + 1] ? argv[pi + 1] : "all";
if (!["all", "prepare", "verify", "visual"].includes(phase)) {
  console.error(`verify-all.mjs: --phase must be all|prepare|verify|visual (got ${phase})`);
  process.exit(2);
}

const di = argv.indexOf("--dirty-frames");
const rawDirtyFrames = di >= 0 && argv[di + 1] ? argv[di + 1].trim() : "";
const dirtySnapshotFlag = (process.env.HTMLVIDEO_VERIFY_DIRTY_SNAPSHOT || "1").trim().toLowerCase();
const dirtySnapshotEnabled = !["0", "false", "off", "no"].includes(dirtySnapshotFlag);
const parsedDirtyFrames = (() => {
  if (!dirtySnapshotEnabled || !rawDirtyFrames) return [];
  const nums = rawDirtyFrames
    .split(",")
    .map((s) => s.trim())
    .filter(Boolean)
    .map((s) => Number(s));
  if (!nums.length || nums.some((n) => !Number.isInteger(n) || n < 0)) return [];
  return [...new Set(nums)].sort((a, b) => a - b);
})();

const pad2 = (n) => String(n).padStart(2, "0");

function planDirtySnapshot(atStr) {
  if (!parsedDirtyFrames.length) return null;
  const mids = atStr.split(",").map((s) => s.trim()).filter(Boolean);
  if (mids.length < 2 || parsedDirtyFrames.length >= mids.length) return null;
  if (parsedDirtyFrames.some((idx) => idx < 0 || idx >= mids.length)) return null;
  const snapDir = path.join(videodir, "snapshots");
  if (!fs.existsSync(snapDir)) return null;
  let existing = [];
  try {
    existing = fs.readdirSync(snapDir).filter((f) => /^frame-\d+-at-[\d.]+s\.png$/.test(f));
  } catch {
    return null;
  }
  const byIdx = new Map();
  for (const f of existing) {
    const m = /^frame-(\d+)-at-([\d.]+)s\.png$/.exec(f);
    if (!m) continue;
    byIdx.set(Number(m[1]), { file: f, t: Number(m[2]) });
  }
  const dirtySet = new Set(parsedDirtyFrames);
  for (let i = 0; i < mids.length; i++) {
    if (dirtySet.has(i)) continue;
    const hit = byIdx.get(i);
    const expectedT = Number(mids[i]);
    if (!hit || !Number.isFinite(expectedT) || Math.abs(hit.t - expectedT) > 0.05) {
      return null;
    }
  }
  return {
    dirtyIndices: parsedDirtyFrames,
    dirtyAt: parsedDirtyFrames.map((i) => mids[i]).join(","),
    totalFrames: mids.length,
  };
}

function mergeDirtySnapshots(tmpDir, dirtyIndices) {
  const snapDir = path.join(videodir, "snapshots");
  fs.mkdirSync(snapDir, { recursive: true });
  const captured = fs
    .readdirSync(tmpDir)
    .filter((f) => /^frame-\d+-at-[\d.]+s\.png$/.test(f))
    .sort((a, b) => {
      const na = Number(/^frame-(\d+)-/.exec(a)[1]);
      const nb = Number(/^frame-(\d+)-/.exec(b)[1]);
      return na - nb;
    });
  if (captured.length !== dirtyIndices.length) {
    throw new Error(
      `dirty snapshot count mismatch: captured ${captured.length}, expected ${dirtyIndices.length}`,
    );
  }
  const existing = fs.readdirSync(snapDir);
  for (let k = 0; k < dirtyIndices.length; k++) {
    const globalIdx = dirtyIndices[k];
    const prefix = `frame-${pad2(globalIdx)}-at-`;
    for (const old of existing) {
      if (old.startsWith(prefix) && old.endsWith(".png")) {
        try { fs.unlinkSync(path.join(snapDir, old)); } catch {}
      }
    }
    const srcName = captured[k];
    const suffix = srcName.replace(/^frame-\d+-/, "");
    const dstName = `frame-${pad2(globalIdx)}-${suffix}`;
    fs.copyFileSync(path.join(tmpDir, srcName), path.join(snapDir, dstName));
  }
}

function run(cmd, args, { timeout = 300_000 } = {}) {
  const r = spawnSync(cmd, args, {
    cwd: videodir, timeout, encoding: "utf8", maxBuffer: 64 * 1024 * 1024,
  });
  if (r.error) {
    return {
      error: r.signal === "SIGTERM"
        ? `timeout after ${timeout / 1000}s`
        : r.error.message,
      status: null, stdout: "", stderr: "",
    };
  }
  return { error: null, status: r.status, stdout: r.stdout || "", stderr: r.stderr || "" };
}

const combined = (r) => (r.stdout + "\n" + r.stderr).trim();

function prepare() {
  /* ── known-failure autofix pass (deterministic, no model) ───────────── */
  /* Catalog entries with mode="autofix" run here, in catalog order, before the
   * font-imports / transitions steps so their fixes land upstream of the checks
   * that depend on them (assemble before transitions, duration-strip before
   * transitions inject).                                  */
  const isStub = () => {
    try {
      const idx = fs.readFileSync(path.join(videodir, "index.html"), "utf8");
      return (idx.match(/data-composition-src="compositions\/frames\//g) || []).length === 0;
    } catch {
      return false;
    }
  };
  console.log("\n── known-failure autofix pass ──");
  {
    const autofixCtx = {
      videodir,
      stub: isStub(),
      digitSelectors: [], lintErrors: [], checkErrors: [],
      transitions: { status: 0, error: null },
      digitTell: new Map(), googleImport: new Map(),
    };
    let changedAny = false;
    for (const entry of KNOWN_FAILURES) {
      if (entry.mode !== "autofix" || typeof entry.autofix !== "function") continue;
      const hits = entry.match(autofixCtx) || [];
      if (!hits.length) continue;
      try {
        const r = entry.autofix(autofixCtx, hits);
        const mark = r.changed ? "✓" : "✗";
        console.log(`  ${mark} ${entry.id}: ${r.note}${r.changed ? ` (${hits.length} hit(s))` : ""}`);
        if (r.changed) changedAny = true;
      } catch (e) {
        console.log(`  ✗ ${entry.id}: autofix crashed: ${e.message}`);
        return 2;
      }
    }
    if (isStub()) {
      console.log("  ✗ index.html is still an un-assembled stub after autofix");
      return 2;
    }
    console.log(changedAny
      ? "  → autofix applied changes; continuing to font-imports + transitions inject."
      : "  → no autofix hits (or autofixes idempotent); continuing.");
  }

  /* ── font-imports (non-fatal) ────────────────────────────────────────── */
  console.log("\n── font-imports ──");
  const fontFlag = (process.env.HTMLVIDEO_FONT_IMPORTS || "").trim().toLowerCase();
  if (fontFlag === "0" || fontFlag === "false" || fontFlag === "off" || fontFlag === "no") {
    console.log(`  ⚠ skipped (HTMLVIDEO_FONT_IMPORTS=${fontFlag})`);
  } else {
    const fi = run(
      "node",
      ["/app/scripts/font-imports.mjs", "--videodir", videodir, "--scope", "all"],
      { timeout: 60_000 },
    );
    const text = combined(fi);
    if (fi.error || fi.status == null || fi.status > 1) {
      console.log("  ⚠ font-imports failed: " + (fi.error || text || `exit ${fi.status}`));
    } else if (fi.status === 1) {
      console.log("  ⚠ unresolved families (non-fatal):\n  " + text.split("\n").join("\n  "));
    } else {
      console.log("  " + (text || "ok").split("\n").join("\n  "));
      console.log("  ✓ font-imports");
    }
  }

  /* ── transitions inject (idempotent) ─────────────────────────────────── */
  console.log("\n── transitions inject ──");
  {
    const inj = run("node", ["/app/scripts/transitions.mjs", "inject", "--videodir", videodir], { timeout: 60_000 });
    if (inj.error || inj.status !== 0) {
      console.log("  ✗ inject failed: " + (inj.error || combined(inj)));
      console.log("  → prepare blocker (exit 2) — not a model fix");
      return 2;
    } else {
      console.log("  " + combined(inj).split("\n").join("\n  "));
      console.log("  ✓ transitions inject");
    }
  }

  console.log("verify-all: prepare done ✓");
  return 0;
}

function mechanicalGate() {
  /* lint + check + structural + transitions. Non-zero: no snapshot, no VISUAL_GATE. */
  console.log("\n── mechanical gate (verify-report) ──");
  const rep = run("node", ["/app/scripts/verify-report.mjs", "--videodir", videodir], { timeout: 600_000 });
  if (rep.stdout) process.stdout.write(rep.stdout + (rep.stdout.endsWith("\n") ? "" : "\n"));
  if (rep.stderr) process.stderr.write(rep.stderr + (rep.stderr.endsWith("\n") ? "" : "\n"));
  if (rep.error) {
    console.error(`verify-all: verify-report ${rep.error}`);
    return 2;
  }
  if (rep.status !== 0) {
    console.log(
      `\nverify-all: mechanical gate FAIL (report exit ${rep.status}) — visual gate not opened. `
      + "Fix the findings above, then rerun the verify phase (prepare already ran).",
    );
    return rep.status;
  }
  return 0;
}

function runSnapshot(args, { allowRetry = true } = {}) {
  let snap = run("npx", args, { timeout: 300_000 });
  if (allowRetry && (snap.error || snap.status !== 0)) {
    console.error(`verify-all: snapshot attempt 1 failed (${snap.error || `exit ${snap.status}`}) — retrying once`);
    snap = run("npx", args, { timeout: 300_000 });
  }
  return snap;
}

function visualGate({ allowRetry = true } = {}) {
  /* midpoints → snapshot → pixels. Caller must only invoke after mechanicalGate() === 0. */
  console.log("\n── visual gate (snapshot + pixels) ──");
  const mp = run("node", ["/app/scripts/frame-midpoints.mjs", "--videodir", videodir], { timeout: 30_000 });
  if (mp.error || !mp.stdout.trim()) {
    console.error(`verify-all: frame midpoints unavailable: ${mp.error || "empty output"}`);
    return 2;
  }
  const AT = mp.stdout.trim();
  if (mp.stderr.trim()) console.log("  " + mp.stderr.trim().split("\n").join("\n  "));
  console.log("  AT:", AT);
  const dirtyPlan = planDirtySnapshot(AT);
  let usedDirty = false;
  if (dirtyPlan) {
    const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "hf-dirty-snap-"));
    try {
      console.log(
        `  incremental dirty snapshot: [${dirtyPlan.dirtyIndices.join(",")}] (${dirtyPlan.dirtyIndices.length}/${dirtyPlan.totalFrames} frames) AT=${dirtyPlan.dirtyAt}`,
      );
      const snap = runSnapshot(
        ["hyperframes", "snapshot", videodir, "--at", dirtyPlan.dirtyAt, "--output", tmpDir, "--no-end", "--describe", "false"],
        { allowRetry },
      );
      if (snap.error || snap.status !== 0) {
        console.error(`verify-all: snapshot failed: ${snap.error || combined(snap)}`);
        return 2;
      }
      if (snap.stdout) process.stdout.write(snap.stdout);
      if (snap.stderr) process.stderr.write(snap.stderr);
      mergeDirtySnapshots(tmpDir, dirtyPlan.dirtyIndices);
      usedDirty = true;
    } finally {
      try { fs.rmSync(tmpDir, { recursive: true, force: true }); } catch {}
    }
  } else {
    const snap = runSnapshot(
      ["hyperframes", "snapshot", videodir, "--at", AT, "--no-end", "--describe", "false"],
      { allowRetry },
    );
    if (snap.error || snap.status !== 0) {
      console.error(`verify-all: snapshot failed: ${snap.error || combined(snap)}`);
      return 2;
    }
    if (snap.stdout) process.stdout.write(snap.stdout);
    if (snap.stderr) process.stderr.write(snap.stderr);
  }
  const vpArgs = ["/app/scripts/verify-pixels.py", "--videodir", videodir];
  if (usedDirty) vpArgs.push("--rebuild-contact-sheet");
  const vp = run("python3", vpArgs, { timeout: 120_000 });
  if (vp.stdout) process.stdout.write(vp.stdout + (vp.stdout.endsWith("\n") ? "" : "\n"));
  if (vp.stderr) process.stderr.write(vp.stderr);
  if (vp.error) {
    console.error(`verify-all: verify-pixels unavailable: ${vp.error}`);
    return 2;
  }

  if (vp.status === 0) {
    console.log("\nverify-all: MECHANICAL+VISUAL PASS — contact sheet written, pixels clean.");
    console.log("VISUAL_GATE: PASS");
    return 0;
  }
  console.log(
    `\nverify-all: MECHANICAL PASS / VISUAL FAIL (pixels) — contact sheet written, pixels FAIL (${vp.status}).`,
  );
  console.log("VISUAL_GATE: FAIL");
  return 1;
}

function runAsync(cmd, args, { timeout = 300_000, signal = null } = {}) {
  return new Promise((resolve) => {
    const child = spawn(cmd, args, { cwd: videodir, stdio: ["ignore", "pipe", "pipe"] });
    let stdout = "";
    let stderr = "";
    let settled = false;
    const finish = (res) => {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      if (signal) signal.removeEventListener("abort", onAbort);
      resolve(res);
    };
    const killTree = () => {
      try { child.kill("SIGTERM"); } catch {}
    };
    const onAbort = () => {
      killTree();
      finish({ error: "aborted", status: null, stdout, stderr });
    };
    if (signal) {
      if (signal.aborted) {
        onAbort();
        return;
      }
      signal.addEventListener("abort", onAbort, { once: true });
    }
    const timer = setTimeout(() => {
      killTree();
      finish({ error: `timeout after ${timeout / 1000}s`, status: null, stdout, stderr });
    }, timeout);
    child.stdout.setEncoding("utf8");
    child.stderr.setEncoding("utf8");
    child.stdout.on("data", (d) => { stdout += d; });
    child.stderr.on("data", (d) => { stderr += d; });
    child.on("error", (err) => finish({ error: err.message, status: null, stdout, stderr }));
    child.on("close", (code) => finish({ error: null, status: code, stdout, stderr }));
  });
}

async function visualGateAsync(signal) {
  const out = [];
  const err = [];
  out.push("\n── visual gate (snapshot + pixels) ──\n");
  const mp = await runAsync("node", ["/app/scripts/frame-midpoints.mjs", "--videodir", videodir], { timeout: 30_000, signal });
  if (signal?.aborted) return { status: 2, out, err };
  if (mp.error || !mp.stdout.trim()) {
    err.push(`verify-all: frame midpoints unavailable: ${mp.error || "empty output"}\n`);
    return { status: 2, out, err };
  }
  const AT = mp.stdout.trim();
  if (mp.stderr.trim()) out.push("  " + mp.stderr.trim().split("\n").join("\n  ") + "\n");
  out.push(`  AT: ${AT}\n`);
  const dirtyPlan = planDirtySnapshot(AT);
  let usedDirty = false;
  if (dirtyPlan) {
    const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "hf-dirty-snap-"));
    try {
      out.push(
        `  incremental dirty snapshot: [${dirtyPlan.dirtyIndices.join(",")}] (${dirtyPlan.dirtyIndices.length}/${dirtyPlan.totalFrames} frames) AT=${dirtyPlan.dirtyAt}\n`,
      );
      const snap = await runAsync(
        "npx",
        ["hyperframes", "snapshot", videodir, "--at", dirtyPlan.dirtyAt, "--output", tmpDir, "--no-end", "--describe", "false"],
        { timeout: 300_000, signal },
      );
      if (signal?.aborted) return { status: 2, out, err };
      if (snap.error || snap.status !== 0) {
        err.push(`verify-all: snapshot failed: ${snap.error || combined(snap)}\n`);
        return { status: 2, out, err, snapshotFailed: true };
      }
      if (snap.stdout) out.push(snap.stdout);
      if (snap.stderr) err.push(snap.stderr);
      mergeDirtySnapshots(tmpDir, dirtyPlan.dirtyIndices);
      usedDirty = true;
    } finally {
      try { fs.rmSync(tmpDir, { recursive: true, force: true }); } catch {}
    }
  } else {
    const snap = await runAsync("npx", ["hyperframes", "snapshot", videodir, "--at", AT, "--no-end", "--describe", "false"], { timeout: 300_000, signal });
    if (signal?.aborted) return { status: 2, out, err };
    if (snap.error || snap.status !== 0) {
      err.push(`verify-all: snapshot failed: ${snap.error || combined(snap)}\n`);
      return { status: 2, out, err, snapshotFailed: true };
    }
    if (snap.stdout) out.push(snap.stdout);
    if (snap.stderr) err.push(snap.stderr);
  }
  const vpArgs = ["/app/scripts/verify-pixels.py", "--videodir", videodir];
  if (usedDirty) vpArgs.push("--rebuild-contact-sheet");
  const vp = await runAsync("python3", vpArgs, { timeout: 120_000, signal });
  if (signal?.aborted) return { status: 2, out, err };
  if (vp.stdout) out.push(vp.stdout + (vp.stdout.endsWith("\n") ? "" : "\n"));
  if (vp.stderr) err.push(vp.stderr);
  if (vp.error) {
    err.push(`verify-all: verify-pixels unavailable: ${vp.error}\n`);
    return { status: 2, out, err };
  }
  if (vp.status === 0) {
    out.push("\nverify-all: MECHANICAL+VISUAL PASS — contact sheet written, pixels clean.\n");
    out.push("VISUAL_GATE: PASS\n");
    return { status: 0, out, err };
  }
  out.push(`\nverify-all: MECHANICAL PASS / VISUAL FAIL (pixels) — contact sheet written, pixels FAIL (${vp.status}).\n`);
  out.push("VISUAL_GATE: FAIL\n");
  return { status: 1, out, err };
}

async function verify() {
  const parallelFlag = (process.env.HTMLVIDEO_VERIFY_PARALLEL || "1").trim().toLowerCase();
  if (["0", "false", "off", "no"].includes(parallelFlag)) {
    const rc = mechanicalGate();
    if (rc !== 0) return rc;
    return visualGate();
  }
  // P0-1 (6b0d1517): run mechanical gate (verify-report) and visual gate
  // (midpoints -> snapshot -> verify-pixels) concurrently. Preserve exact
  // stdout & exit-code contract: if mechanical gate fails, abort visual gate
  // and never emit VISUAL_GATE.
  const ac = new AbortController();
  const mechPromise = runAsync("node", ["/app/scripts/verify-report.mjs", "--videodir", videodir], { timeout: 600_000 });
  const visPromise = visualGateAsync(ac.signal);

  const rep = await mechPromise;
  console.log("\n── mechanical gate (verify-report) ──");
  if (rep.stdout) process.stdout.write(rep.stdout + (rep.stdout.endsWith("\n") ? "" : "\n"));
  if (rep.stderr) process.stderr.write(rep.stderr + (rep.stderr.endsWith("\n") ? "" : "\n"));
  if (rep.error) {
    ac.abort();
    await visPromise;
    console.error(`verify-all: verify-report ${rep.error}`);
    return 2;
  }
  if (rep.status !== 0) {
    ac.abort();
    await visPromise;
    console.log(
      `\nverify-all: mechanical gate FAIL (report exit ${rep.status}) — visual gate not opened. `
      + "Fix the findings above, then rerun the verify phase (prepare already ran).",
    );
    return rep.status;
  }

  const vis = await visPromise;
  if (vis.snapshotFailed) {
    console.error("verify-all: parallel snapshot failed — retrying visual gate serially once");
    return visualGate({ allowRetry: false });
  }
  for (const s of vis.out) process.stdout.write(s);
  for (const s of vis.err) process.stderr.write(s);
  return vis.status;
}

console.log(`══ verify-all [${phase}] ══`);
console.log("videodir:", videodir);
let rc = 0;
if (phase === "all" || phase === "prepare") rc = prepare();
if (rc === 0 && (phase === "all" || phase === "verify")) rc = await verify();
if (rc === 0 && phase === "visual") rc = visualGate();
process.exit(rc);
