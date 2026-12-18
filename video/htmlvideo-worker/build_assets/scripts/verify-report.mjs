#!/usr/bin/env node
/**
 * verify-report.mjs — one-shot deterministic diagnosis report for /aiflow-verify-frame.
 *
 * Replaces the model-driven "poke one file / run one grep per round" discovery
 * phase with a single command that prints everything the playbook needs:
 * Mechanical gates only: per-frame structural + transitions-verify +
 * lint --json + check findings + actionable summary.
 *
 * Assumed done upstream (not re-checked here):
 *   project files / frame completeness — verify.py::_validate_prerequisites
 *   index assembly — frame-html (_assemble_index) + prepare autofix
 *   midpoints / snapshot — verify-all visual gate (only after GATE PASS)
 *
 * Usage:
 *   node /app/scripts/verify-report.mjs --videodir /abs/project
 *
 * Exit codes:
 *   0 = gates pass                               -> go straight to snapshot
 *   1 = findings with a mechanical fix          -> playbook, batched fixes,
 *                                                  rerun ONLY this report
 *   2 = infrastructure/project blocker          -> surface and stop
 *
 * Read-only. Deterministic. No dependencies. Runs every child with
 * cwd = videodir, so it never trusts the caller's shell cwd.
 */

import { spawnSync } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import {
  parseCheckJson,
  parseCheckText,
  extractJsonObject,
  checkParseContradiction,
  checkParseMismatch,
  jsonDeclaredErrorCount,
  jsonLintErrorCount,
  findingsPayload,
  FINDINGS_JSON_PREFIX,
  frameStartTimes,
  frameTimeRanges,
  transitionWindows,
  splitSharedStageCrossfade,
  splitCanvasOverflow,
  splitEscapedContainer,
  selectErrorsForReport,
} from "./lib/verify-check-parse.mjs";
import { matchKnownFailures, renderPrompt } from "./known-failures.mjs";

const argv = process.argv.slice(2);
const vi = argv.indexOf("--videodir");
const videodir = path.resolve(vi >= 0 ? argv[vi + 1] || "" : process.cwd());

const out = [];
const say = (...a) => out.push(a.join(" "));
const rel = (p) => (p.startsWith(videodir) ? p.slice(videodir.length + 1) : p);

function run(cmd, args, { timeout = 300_000 } = {}) {
  const r = spawnSync(cmd, args, {
    cwd: videodir, timeout, encoding: "utf8", maxBuffer: 32 * 1024 * 1024,
  });
  if (r.error) {
    return { error: String(r.signal === "SIGTERM" ? `timeout after ${timeout / 1000}s` : r.error.message), status: null, stdout: "", stderr: "" };
  }
  return { error: null, status: r.status, stdout: r.stdout || "", stderr: r.stderr || "" };
}

const trunc = (s, n = 140) => (s.length > n ? s.slice(0, n - 1) + "…" : s);

say("══ verify-report ══");
say("videodir:", videodir);

const framesDir = path.join(videodir, "compositions", "frames");
const diskFrames = fs.existsSync(framesDir)
  ? fs.readdirSync(framesDir).filter((f) => f.endsWith(".html"))
  : [];

/* ── per-frame structural gate (frame-selfcheck) ────────────────────────── */
say("");
say("── per-frame structural gate (frame-selfcheck) ──");
const self = { pass: 0, digit: [], other: [] };
for (const fname of diskFrames) {
  const fr = run("node", ["/app/scripts/frame-selfcheck.mjs", path.join(framesDir, fname)], { timeout: 30_000 });
  if (fr.status === 0) {
    self.pass += 1;
    continue;
  }
  const fails = (fr.stdout + "\n" + fr.stderr).split("\n").filter((l) => l.includes("[FAIL]"));
  for (const l of fails) {
    const clean = l.replace(/\[FAIL\]\s*/, "").trim();
    if (clean.startsWith("digit-led selector")) self.digit.push(`${fname}: ${clean}`);
    else self.other.push(`${fname}: ${clean}`);
  }
}
say(`  PASS ${self.pass}/${diskFrames.length}`);
for (const d of self.digit.slice(0, 30)) say(`  ✗ ${d}`);
if (self.digit.length > 30) say(`    …+${self.digit.length - 30} more`);
for (const o of self.other.slice(0, 10)) say(`  ⚠ ${o}`);
if (self.other.length > 10) say(`    …+${self.other.length - 10} more`);

/* ── transitions verify ─────────────────────────────────────────────────── */
say("");
say("── transitions verify ──");
const tv = run("node", ["/app/scripts/transitions.mjs", "verify", "--videodir", videodir], { timeout: 30_000 });
if (tv.error) {
  say(`  ⚠ cannot run: ${tv.error}`);
} else {
  const lines = (tv.stdout + tv.stderr).split("\n").filter(Boolean);
  if (tv.status === 0) {
    say("  " + lines.filter((l) => l.includes("verified")).join("\n  ") || "  ✓ ok");
  } else {
    say(`  ✗ exit ${tv.status} — ${(lines[0] || "").slice(0, 100)}`);
    for (const l of lines.slice(1, 6)) say("      " + trunc(l, 110));
  }
}

/* ── check (also embeds @hyperframes/lint in json.lint; reuse to avoid double lint) ── */
const check = run("npx", ["hyperframes", "check", ".", "--json"], { timeout: 300_000 });
const checkOk = check.status === 0;
const checkJson = check.error ? null : extractJsonObject(check.stdout);

/* ── lint (json) ────────────────────────────────────────────────────────── */
say("");
say("── lint ──");
const reusedLintJson =
  checkJson && checkJson.lint && Array.isArray(checkJson.lint.findings)
    ? checkJson.lint
    : null;
const lint = reusedLintJson
  ? { error: null, status: reusedLintJson.ok ? 0 : 1, stdout: "", stderr: "" }
  : run("npx", ["hyperframes", "lint", ".", "--json"], { timeout: 120_000 });
let lintOk = null;
let lintErrors = [];
let warnByCode = new Map();
let digitTell = new Map();   // file -> count
let googleImport = new Map(); // file -> count

function parseLintJson(stdout) {
  const first = stdout.indexOf("{");
  const last = stdout.lastIndexOf("}");
  if (first === -1 || last <= first) return null;
  try {
    return JSON.parse(stdout.slice(first, last + 1));
  } catch {
    return null;
  }
}

if (lint.error) {
  say(`  ⚠ cannot run lint: ${lint.error}`);
} else {
  const j = reusedLintJson || parseLintJson(lint.stdout);
  if (j && Array.isArray(j.findings)) {
    lintOk = !!j.ok;
    const filesLabel = j.filesScanned ?? (reusedLintJson ? "check.lint" : "?");
    say(`  ok=${j.ok}  errors=${j.errorCount}  warnings=${j.warningCount}  infos=${j.infoCount}  files=${filesLabel}`);
    for (const f of j.findings) {
      const file = rel(f.file || f.sourceFile || "?");
      if (f.severity === "error") {
        lintErrors.push({
          file,
          code: f.code,
          selector: f.selector ? String(f.selector) : "",
          fixHint: f.fixHint ? String(f.fixHint) : "",
          msg: trunc(f.message, 160),
        });
      } else if (f.severity === "warning") {
        const e = warnByCode.get(f.code) || 0;
        warnByCode.set(f.code, e + 1);
        if (f.code === "id_requires_css_escape") digitTell.set(file, (digitTell.get(file) || 0) + 1);
        if (f.code === "google_fonts_import") googleImport.set(file, (googleImport.get(file) || 0) + 1);
      }
    }
    if (lintErrors.length) {
      say("  ERRORS:");
      for (const e of lintErrors) {
        const hint = e.fixHint ? `  [hint: ${trunc(e.fixHint, 200)}]` : "";
        say(`    ✗ ${e.code}  ${e.file} — ${e.msg}${hint}`);
      }
    }
    if (digitTell.size) {
      say("  digit-led id names (id_requires_css_escape warnings) — the tell, NOT the defect:");
      for (const [file, n] of digitTell) say(`    ${file}: ${n}`);
      say("    (digit-led ids are legal when selectors use [id=…]/[class~=…] or getElementById — the structural gate above is the proof)");
    }
    if (googleImport.size) {
      say("  google_fonts_import (warning, non-blocker):");
      for (const [file, n] of googleImport) say(`    ${file}: ${n}`);
    }
    const others = [...warnByCode].filter(([c]) => c !== "id_requires_css_escape" && c !== "google_fonts_import");
    if (others.length) say("  other warnings: " + others.map(([c, n]) => `${c}×${n}`).join(", "));
  } else {
    say(`  ⚠ lint --json unparseable (exit ${lint.status}); raw tail:`);
    say("    " + trunc((lint.stdout + lint.stderr).split("\n").filter(Boolean).slice(-3).join(" | "), 200));
    lintOk = lint.status === 0;
  }
}

/* ── check ──────────────────────────────────────────────────────────────── */
say("");
say("── check ──");
// Prefer --json: Layout lines are `✗ t=… content_overlap …` without `code:`,
// so the old text regex silently dropped every layout error (2026-11-22).
let chk = { errors: [], warns: [], infos: [] };
let checkParseMode = "none";
let checkContradiction = false;
let checkMismatch = null;
let stageXfadeDemoted = 0;
if (check.error) {
  say(`  ⚠ cannot run check: ${check.error}`);
} else {
  const indexPath = path.join(videodir, "index.html");
  const indexHtml = fs.existsSync(indexPath) ? fs.readFileSync(indexPath, "utf8") : "";
  const frameStarts = indexHtml ? frameStartTimes(indexHtml) : new Map();
  const frameRanges = indexHtml ? frameTimeRanges(indexHtml) : [];
  const json = checkJson;
  const contradictionOpts = {};
  if (json) {
    chk = parseCheckJson(json, { root: videodir, frameStarts, frameRanges });
    checkParseMode = "json";
    contradictionOpts.declaredErrorCount = jsonDeclaredErrorCount(json);
    contradictionOpts.lintErrorCount = jsonLintErrorCount(json);
    checkMismatch = checkParseMismatch(contradictionOpts.declaredErrorCount, chk.errors.length);
  } else {
    chk = parseCheckText(`${check.stdout}\n${check.stderr}`);
    checkParseMode = "text-fallback";
    say("  ⚠ check --json unparseable; used text fallback parser");
  }
  checkContradiction = checkParseContradiction(check.status, chk, contradictionOpts);
  // Promote severe unreadability (`contrast_aa_failure` with ratio < 2.5, e.g.
  // 1.4:1 yellow #F2D160 on white #FFFFFF in 6b06 F5) from non-held warning to
  // blocking error AFTER checkParseMismatch/checkContradiction so CLI errorCount
  // accounting stays exact. Skip caption words and low-alpha mid-fade samples.
  const severeContrastFlag = (process.env.HTMLVIDEO_VERIFY_SEVERE_CONTRAST || "1").trim().toLowerCase();
  if (!["0", "false", "off", "no"].includes(severeContrastFlag) && chk.warns.length) {
    const keptWarns = [];
    for (const w of chk.warns) {
      const lowAlpha = /rgba\(\s*\d+\s*,\s*\d+\s*,\s*\d+\s*,\s*0\.[0-5]/i.test(String(w.fg || ""));
      const isCaption = /#caption-word|\.caption-line/i.test(`${w.selector || ""} ${w.msg || ""}`);
      if (
        w.code === "contrast_aa_failure"
        && typeof w.ratio === "number"
        && w.ratio > 0
        && w.ratio < 2.5
        && !lowAlpha
        && !isCaption
      ) {
        const suggest = w.suggestedColor
          ? `Use high-contrast text color (e.g. ${w.suggestedColor} or #1A1A1A on light / #FFFFFF on dark; fg=${w.fg || "?"} on bg=${w.bg || "?"}).`
          : `Use dark ink (#1A1A1A) on light surfaces or #FFFFFF on dark surfaces (ratio ${w.ratio}:1 < 2.5:1).`;
        chk.errors.push({
          ...w,
          mark: "✗",
          fixHint: w.fixHint || suggest,
        });
      } else {
        keptWarns.push(w);
      }
    }
    chk.warns = keptWarns;
  }
  // Promote real off-canvas text clipping (`canvas_overflow`, e.g. 6b082a5b F2
  // `span.tail` right=2032 > 1920) from info to blocking error AFTER
  // checkParseMismatch/checkContradiction accounting. Skip captions,
  // mid-transition push-slide frames, and <8px subpixel bleed; never promote
  // noisy `text_box_overflow`.
  const canvasOverflowFlag = (process.env.HTMLVIDEO_VERIFY_CANVAS_OVERFLOW || "1").trim().toLowerCase();
  if (!["0", "false", "off", "no"].includes(canvasOverflowFlag) && chk.infos.length) {
    const windows = indexHtml ? transitionWindows(indexHtml) : [];
    const compW = Number(/\bdata-width="(\d+)"/.exec(indexHtml || "")?.[1]) || 1920;
    const compH = Number(/\bdata-height="(\d+)"/.exec(indexHtml || "")?.[1]) || 1080;
    const { kept, promoted } = splitCanvasOverflow(chk.infos, windows, { width: compW, height: compH });
    if (promoted.length) {
      chk.infos = kept;
      chk.errors.push(...promoted);
      say(`  ℹ promoted ${promoted.length} real canvas_overflow finding(s) from info to error`);
    }
  }
  // S1-3: Promote non-transition, non-decorative `escaped_container` warnings
  // (e.g. 6b083ee7 F2 pills clipped by `#stage-card { overflow: hidden }`) to
  // blocking errors AFTER checkParseMismatch/checkContradiction accounting.
  const escapedContainerFlag = (process.env.HTMLVIDEO_VERIFY_ESCAPED_CONTAINER || "1").trim().toLowerCase();
  if (!["0", "false", "off", "no"].includes(escapedContainerFlag) && chk.warns.length) {
    const windows = indexHtml ? transitionWindows(indexHtml) : [];
    const { kept, promoted } = splitEscapedContainer(chk.warns, windows);
    if (promoted.length) {
      chk.warns = kept;
      chk.errors.push(...promoted);
      say(`  ℹ promoted ${promoted.length} real escaped_container finding(s) from warning to error`);
    }
  }
  // Shared-stage crossfade self-overlaps are unfixable in any single frame
  // (see verify-check-parse.mjs) — demote to info AFTER errorCount accounting.
  const stageXfadeFlag = (process.env.HTMLVIDEO_VERIFY_STAGE_XFADE_FILTER || "1").trim().toLowerCase();
  if (!["0", "false", "off", "no"].includes(stageXfadeFlag) && chk.errors.length) {
    const windows = indexHtml ? transitionWindows(indexHtml) : [];
    const { kept, demoted } = splitSharedStageCrossfade(chk.errors, windows);
    if (demoted.length) {
      stageXfadeDemoted = demoted.length;
      chk.errors = kept;
      for (const d of demoted) {
        chk.infos.push({ ...d, mark: "ℹ", msg: `${d.msg} (shared-stage crossfade self-overlap — expected)` });
      }
      say(`  ℹ demoted ${demoted.length} shared-stage crossfade self-overlap(s) to info`);
    }
  }
  const isCaptionFP = (c) =>
    c.code === "text_box_overflow" && /#caption-word|\.caption-line/.test(c.msg);
  say(
    `  exit=${check.status}  parse=${checkParseMode}  ✗=${chk.errors.length}  ⚠=${chk.warns.length}  ℹ=${chk.infos.length}`,
  );
  // Use "in <file>" — never "@path". Claude Code treats @mentions as file
  // attachments and auto-injects whole HTML into the fix prompt (~70KB).
  const printGroup = (list, omitted = 0) => {
    for (const c of list) {
      const tag = isCaptionFP(c) ? "  (expected false-positive — see known-failures caption-text-box-overflow)" : "";
      // Render the CLI's own fixHint for codes the catalog doesn't own
      // (content_overlap & text_occluded fixHints suggest generic allow-*
      // opt-outs for every finding, so skip them; canvas_overflow &
      // escaped_container only render our safe overridden fixHint, never raw
      // CLI hints that suggest data-layout-allow-overflow).
      const suppressedCode =
        ["content_overlap", "text_occluded"].includes(c.code)
        || (["canvas_overflow", "escaped_container"].includes(c.code) && c.safeFixHint !== true);
      const hint = c.fixHint && !suppressedCode
        ? `  [hint: ${trunc(c.fixHint, 300)}]`
        : "";
      const where = c.file ? ` in ${c.file}` : "";
      say(`  ${c.mark} [${c.section}] ${c.code}${where} — ${c.msg}${hint}${tag}`);
    }
    if (omitted > 0) say(`    …+${omitted} more`);
  };
  if (chk.errors.length) {
    say("  errors:");
    const selected = selectErrorsForReport(chk.errors, { maxTotal: 60, minPerFile: 5 });
    printGroup(selected.items, selected.omitted);
  }
  if (chk.warns.length) {
    say("  warnings:");
    printGroup(chk.warns.slice(0, 20), Math.max(0, chk.warns.length - 20));
  }
  if (chk.infos.length) {
    const agg = new Map();
    for (const c of chk.infos) agg.set(c.code, (agg.get(c.code) || 0) + 1);
    say("  infos (count only): " + [...agg].map(([c, n]) => `${c}×${n}`).join(", "));
  }
  if (checkMismatch) {
    say(
      `  ✗ PARSER/INFRA: check JSON declares errorCount that parsed findings do not match — `
      + `declared=${checkMismatch.declared} parsed=${checkMismatch.parsed} `
      + "(partial miss; fix the parser before trusting the actionable list)",
    );
  } else if (checkContradiction) {
    say(
      "  ✗ PARSER/INFRA: check exited non-zero but 0 error findings were parsed — "
      + "refusing GATE FAIL with empty actionable list (would burn a no-op model turn)",
    );
  }
  if (checkContradiction) {
    const tail = (check.stdout || check.stderr || "").split("\n").filter(Boolean).slice(-8);
    for (const line of tail) say(`    ${trunc(line, 160)}`);
  }
}

/* ── actionable summary (known-failures single source) ───────────────────── */
say("");
say("── actionable summary ──");
const ctx = {
  videodir,
  digitSelectors: self.digit,
  lintErrors,
  checkErrors: chk.errors,
  transitions: { status: tv.status, error: tv.error },
  digitTell,
  googleImport,
};
let n = 0;
for (const { entry, hits } of matchKnownFailures(ctx)) {
  // autofix entries are owned by verify-all prepare — do not surface them here.
  if (entry.mode === "autofix") continue;
  const text = (renderPrompt(entry, ctx, hits) || "").trim();
  const [head, ...rest] = text.split("\n");
  if (entry.mode === "model") {
    say(`  ${++n}) ${entry.title} — ${head}`);
  } else {
    say(`  • ${entry.title} (${entry.mode === "ignore" ? "known false-positive" : "non-blocking"}) — ${head}`);
  }
  for (const line of rest) say(`     ${line}`);
}
const realErrors = chk.errors.length + lintErrors.length + self.digit.length;
// check exits non-zero for the demoted crossfade rows too; when they were the
// only errors the CLI exit no longer reflects a real finding.
const checkGateOk = checkOk || (stageXfadeDemoted > 0 && chk.errors.length === 0 && !checkContradiction);
const gate = (lintOk === true) && checkGateOk && chk.errors.length === 0 && self.digit.length === 0 && !tv.error && tv.status === 0;
say("");
say(`GATE: ${gate ? "PASS ✓ (lint+check+structural+transitions — go to snapshot)" : `FAIL ✗ (lint ok=${lintOk}, check exit=${check.status === null ? "n/a" : check.status}, digit-led selectors=${self.digit.length}, transitions=${tv.error ? "n/a" : tv.status === 0 ? "ok" : tv.status}, ${realErrors} error finding(s))`}`);
if (!gate) {
  const payload = findingsPayload(chk.errors);
  payload.lint_errors = lintErrors.length;
  payload.lint_error_codes = lintErrors.map((e) => e.code);
  payload.digit_led_selectors = self.digit.length;
  payload.selfcheck_other_fails = self.other.length;
  payload.transitions_ok = !tv.error && tv.status === 0;
  say(FINDINGS_JSON_PREFIX + JSON.stringify(payload));
}

console.log(out.join("\n"));
if (lint.error || check.error || tv.error || checkContradiction) process.exit(2);
process.exit(gate ? 0 : 1);