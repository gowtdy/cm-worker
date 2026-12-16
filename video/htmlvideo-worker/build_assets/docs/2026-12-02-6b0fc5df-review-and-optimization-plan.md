# `6b0fc5df588c5ae7` 分析结论复核、盲区补充与全链路执行方案（2026-12-02）

> **核验对象**：运行 `6b0fc5df588c5ae7`（意图任务 `6b0fc5c9dc219ea6`，`2026-12-02 07:16:25–07:22:27`，`1080×1920` 竖屏、`code-editorial` 预设、`english|skye-female` 配音）  
> **对标基线**：昨日基线运行 `6b0edeb03d0a3331` 及落地方案 `docs/2026-12-02-6b0edeb0-review-and-optimization-plan.md`  
> **交叉核验数据源**：`log/htmlvideo_worker.log`、`log/claude-debug.log`、`log/api-bodies/*.json`（63 份请求/响应原文）、`log/claude/projects/.../*.jsonl`（27 份完整思维链）、全量帧 HTML / 字幕 / 快照及核心源码（`claude_cli.py`、`frame_html.py`、`visual.py`、`fonts.mjs`、`verify-report.mjs`、`known-failures.mjs`、`frame-selfcheck.mjs`、`frame-packets-core.mjs`、`cli.js`）  
> **当前状态**：✅ **P0 + P1 + P2 全部已落地并完成自动化单测与真实产物回归验收（2026-12-02）**；上线前音频专项（TTS 并发提升 + BGM/SFX 恢复）按约定暂缓。

---

## 一、全链路运行基线与上轮改造验收总表

### 1. 核心指标三方对照（基线 `6b0edeb0` vs 预期 vs 本次 `6b0fc5df` 实测）

| 核心指标 | 基线 `6b0edeb0` | 上轮方案预期 | 本次 `6b0fc5df` 实测 | 验收结论与核心归因 |
|---|---:|---:|---:|---|
| **端到端总耗时 (`htmlvideo`)** | `707.1s` (11.8m) | `260–300s` | **`339.9s` (5.66m)** *(另 intent 4.3s)* | ⚠️ **下降 51.9%**，距目标上限仅差 `40s`：主因是 `verify` 被单行字体错误多拖 **`32.8s`**，外加 TTS 阻塞 `visual` Phase B **`49.1s`** |
| **成片时长 / 渲染耗时** | `86.7s` / `~54s` | `60–66s` | **`64.1s`** / **`41.8s`** (`38.4s` CLI) | ⚠️ 时长表面达标（系本次改用常速音色 `skye-female` `2.31 wps`；慢音色通路实则漏接，见下文） |
| **LLM Uncached Input** | `175,980` | `92k–102k` | **`230,831`** *(+31.2%)* | ❌ **未达标（反升）**：4 大意外黑洞合计多烧 **`~136k`**（`verify` `68.9k` + `visual` 未预热 `24.0k` + 4 次重试 `23.5k` + `frame_html` 3/8 缓存落空 `20.0k`） |
| **LLM Cache Read** | `62,208` (3/8 命中) | `95k–105k` (8/8 命中) | **`171,008`** (首轮 5/8 + 重试 4/4) | ⚠️ 首轮并发帧命中率由 `37.5%` 升至 **`62.5%`**，但 8 路 60ms 齐发仍触发网关多副本分流致 `3/8` 落空 |
| **LLM Output / Thinking** | `253,293 / 194,354` | `95k–115k / 60k–75k` | **`150,272 / 75,924`** *(-40.7% / -60.9%)* | ✅ Thinking 基本压入目标区间；Output 超出部分主要来自 4 次 `frame_html` 重试（`+20.0k`）与 `F1/F2/F9` 长思考 |
| **视觉一致性与字幕准确率** | `×` 叉号、粗黑框、F9 空窗、6 处错字 | 0 违和、0 错字 | **0 错字、0 叉号、0 粗黑框、0 空窗** | ✅ **核心顽疾 100% 清零**（7/7 处盲 ASR 错字被 DP 对齐全数救回；仅余 5 处细节可精修） |

### 2. 本次运行分阶段精确账本（26 次完成调用 + 1 次取消对冲）

| 阶段 | 墙钟耗时 | 调用次数 | Uncached Input | Cache Read | Output | Thinking | 关键日志事实 |
|---|---:|---:|---:|---:|---:|---:|---|
| `intent` | `4.3s` | 1 | `1,325` | `0` | `322` | `0` | 稳定极速 |
| `init` | `3.6s` | — | — | — | — | — | **漏传 `voice=`**，`BRIEF.md` 无音色字段 |
| `storyboard` | `25.5s` | 1 | `5,900` | `0` | `3,762` | `1,897` | 禁数词指令生效（`-67.3s`），但 **`effort` 仍为 `high`** |
| `audio` (TTS+ASR) | `72.1s` | — | — | — | — | — | 并发 `2` 跑 5 波（每波 `11–18s`），阻塞 Phase B `49.1s` |
| `visual` Phase A | `23.0s` *(并行)* | 1 | `5,017` | `0` | `3,675` | `2,929` | `07:17:39` 完成，空等 TTS 至 `07:18:28` |
| `visual` Phase B | `24.2s` | 9 | `42,937` | `6,912` | `13,610` | `9,814` | 9 路共享 `11,226` 字符前缀，64ms 齐发致 **`0/9` 命中** |
| `packets`+`captions` | `0.5s` | — | — | — | — | — | DP 对齐修正 `Columa`/`Plame`/`choral`/`16 .9`/`Kaluma` 等 7 处错误 |
| `frame_html` | `108.1s` | 13*(+1取消)* | `106,752` | `76,032` | `124,926` | `58,521` | `F9#1` (`103.4s`) 为关键路径；`03#2`/`07#2`/`07#3`/`08#2` 重试 4 次；`09#1-hedge` 跑 4s 被杀 |
| `verify` | `63.7s` | 1 *(6轮/17工具)* | **`68,900`** | `88,064` | `3,977` | `2,763` | `prepare(5s)+R1(5s)+Claude(27.8s)+R2(26s)`，仅删 1 个 `Space Grotesk` |
| `render` | `41.8s` | — | — | — | — | — | `1923` 帧 @ 30fps，`5.7 MB`，编码合成正常 |
| **合计 (`htmlvideo`)** | **`339.9s`** | **26** | **`230,831`** | **`171,008`** | **`150,272`** | **`75,924`** | — |

---

## 二、初版分析结论准确性复核（Review 审计表）

对照底层源码逐行复核上一轮分析结论与初步建议后，判定：**所有现象归因、日志时间线、Token 数据与 2 处漏改定位 100% 准确**；但在初步提出的优化手段中，发现 **4 处关键实现偏差 / 历史踩坑禁区**——若不经本次审校直接改码，会引发主位字体漏删、单测超长报错或 50% 截断重摇事故。

| 初版结论 / 初步建议项 | 源码深挖复核结果 | 准确性判定 | 必须修正的实现细节 / 风险拦截 |
|---|---|---|---|
| **1. `Space Grotesk` 引发 `68.9k` 输入黑洞**<br>初版建议：`font-imports.mjs` 剥离“非主 fallback 字体” + `verify` 放开 `Grep` + 补文件名 | 1. 核查 `scripts/lib/fonts.mjs:367`：`if (i > 0 && ... && dropName(n))` **早已实现了非主位（`i > 0`）死回退剥离**！本次 `font-family: "Space Grotesk", "Inter", sans-serif` 漏网是因为 **`"Space Grotesk"` 位于主位 `i === 0`**；<br>2. 核查 `cli.js:81820` 与 `verify-report.mjs:157`：文件名变成 `?` 的精确根因是 `check --json` 的 lint 条目字段名叫 **`f.sourceFile`**，而独立 `lint --json` 叫 `f.file`，`verify-report.mjs:157` 写死 `f.file \|\| "?"` 导致复用 `checkJson.lint` 时**全量 lint 错误丢失文件名**，进而使 `known-failures.mjs:126` `path.resolve(root, "?")` 失效！ | ⚠️ **根因准，但改法有 3 处偏差** | 1. **`fonts.mjs` 需新增主位孤儿降级**：当 `i === 0` 为未覆盖孤儿族时，若同栈 `i > 0` 存在已覆盖/`frame.md` 字体（如 `"Inter"`），直接移除 `i === 0` 让 `"Inter"` 顺位晋升；若同栈仅有通用族（如 `sans-serif`），则替换为 `frame.md` 同类别主字体；<br>2. **`verify-report.mjs:157` 一行修复**：改为 `rel(f.file \|\| f.sourceFile \|\| "?")`；<br>3. **禁止给 `verify` 放开 `Grep`**：`claude_cli.py:115-145` 禁用 `Grep` 是为省工具 Schema Token 并防多轮乱搜，修好 `sourceFile` 后模型第 1 轮即精准定位；且修改 `frame-worker-card.md:27` 时**必须严守 `≤ 8,000` 字节单测门禁**！ |
| **2. 压降 `frame_html` 思考膨胀**<br>初版附带提及：“可测试将 `frame_html` `thinking` 上限从 `48000` 试验性下调至 `20000`” | 核查 `html_utility/claude_cli.py:93-101` 历史压测注释：`2026-11-26` 实测可见 `<template>` 约 `3.1k–4.5k` tokens，**此前设为 `28000` 曾导致 50% 首轮触顶截断（F2/F4/F5）与 Turn-2 失忆重摇**，提至 `48000` 才恢复 `>90%` 首轮完成率！ | ❌ **高危禁区，必须剔除硬降上限建议** | **严禁下调 `frame_html` 的 `48000` 硬上限**！治理 `F1/F2/F9` 长思考应仅靠 Prompt 纪律（禁止手算 `cqw→px` 字符像素宽度、禁止在 `<thinking>` 内预写整段 CSS/GSAP 代码）软性压降，保留 `48000` 安全跑道防截断。 |
| **3. `frame-selfcheck` 数组 `tl.set([...])` 误杀与自动修复**<br>初版建议：支持数组 `tl.set` + 确定性自动补 `immediateRender: false` | 1. `07#2` 数组 `tl.set(["#s7-minutes", ...], { autoAlpha: 0 }, 0)` 误杀核查完全属实（`frame-selfcheck.mjs:850` 正则仅匹配单引号字符串）；<br>2. **新发现 `frame-selfcheck.mjs:357,367` 正则 `\b` 缺陷**：`0(?:\.0+)?\b` 会把 `autoAlpha: 0.55` 中的 `0.` 误匹配为 `0`（因 `.` 是 `\W`）；<br>3. **连环碰撞陷阱**：若在 `_normalize_frame_html` 中只给延迟 `fromTo` 塞入 `immediateRender: false` 而不检查 `t=0` 隐藏态，会立刻触发 `fromto_immediate_render_false_unhidden` 报错或在 `0..t` 裸露元素！ | ⚠️ **数组误杀准确，自动补参数需防二次碰撞** | 1. 修复 `frame-selfcheck.mjs:850` 支持数组字面量 `tl.set([...])`；<br>2. 修复 `frame-selfcheck.mjs:357,367` 将 `0(?:\.0+)?\b` 改为 `0(?:\.0+)?(?![.\d])`；<br>3. `_normalize_frame_html` 自动修补延迟非退场 `fromTo` 时，**必须在补 `immediateRender: false` 的同时检查并补齐 `tl.set(target, { autoAlpha: 0 }, 0)`**，做到零副作用闭环。 |
| **4. `frame_html` 与 `visual` 缓存并发调度**<br>初版建议：“分 2 波（4+4）并发” | 核查 `frame_html.py:1789-1793` 与 `visual.py:1620-1624`：两者均为单 `ThreadPoolExecutor` 流式 `submit()` + `FIRST_COMPLETED` 事件循环（已废弃旧式 barrier 波次模式以消除木桶效应）。`01#1` 实测 `1.17s` 即完成 Prefill，`3/8` 落空纯粹因为 `idx=1..8` 在 `0.1ms` 内连续 `submit()` 形成 60ms 8 路并发洪峰。 | ⚠️ **机理完全准确，改用流式微错峰更优** | 无需引入复杂的分波 barrier：保留流式线程池，仅在 `idx == 0` 预热（`frame_html` `3.0s`、`visual` `1.8s`）后，对后续 `idx >= 2` 每次 `submit()` 插入 **`0.30–0.35s` 微错峰（stagger）**。8 帧总错峰仅 `~2.1s`，对关键路径影响 `≈0s`，且不改动任何重试/对冲逻辑！ |
| **5. 两处上轮代码漏改（P1-1 & P1-2）**<br>`claude_cli.py` `storyboard` `effort=high` + `htmlvideo_task.py` 漏传 `voice=` | 逐行核对 `claude_cli.py:49-55`、`htmlvideo_task.py:255-271`、`create_pipeline.py:61`、`init_htmlvideo.py:25`：下游函数签名与 `VOICE_WPS_OVERRIDES` 均已就位，唯独顶层入口漏传 `voice` 且 `storyboard` 未改 `medium`。 | ✅ **100% 准确** | 直接按原方案补齐两处遗漏即可闭环。 |

---

## 三、深度复核新发现的 5 项补充盲区

除初版报告已指出的问题外，本轮源码级深挖额外定位到以下 **5 个盲区**：

### 1. 【共享舞台 CSS 特异性缺陷】`.hf-stage-slot[data-accent]` 覆盖了 `done` 与 `active` 的状态区分（F5–F9）
- **源码定位**：`skills/hyperframes-core/scripts/lib/frame-packets-core.mjs:1326, 1408-1411`：
  ```css
  .hf-stage-slot[data-state="active"] { background: ...; opacity: 1; }     /* 特异性 (0,2,0) */
  .hf-stage-slot[data-state="done"]   { background: ...; opacity: 0.92; }  /* 特异性 (0,2,0) */
  .hf-stage-slot[data-accent="coral"]:not([data-state="dim"]) { background: #CC785C; } /* 特异性 (0,3,0)！ */
  ```
- **影响**：在 `code-editorial` 等单强调色预设中，所有槽位都带 `data-accent="coral"`，导致 `(0,3,0)` 规则把 `done` 和 `active` **全部刷成一模一样的实心珊瑚红 `#CC785C`**，观众在 F5/F6 很难一眼看出当前正在讲哪一步。
- **修复**：在 `isHairline`（编辑部细线模式）下，将 `accentCss` 拆分为：
  - `[data-accent="${k}"][data-state="active"]`：实心强调色底 `${c[k]}` + 清晰阴影（高光聚焦当前步骤）；
  - `[data-accent="${k}"][data-state="done"]`：温和瓦片/浅混色底（如 `c.tile` 或 `rgba` 浅底）+ `1px solid ${c[k]}` 描边 + `${ink}`/`${c[k]}` 勾选图标 `✓`（既体现已完成，又不抢夺当前 `active` 步骤的视觉焦点；`!isHairline` 糖果模式保持原样向后兼容）。

### 2. 【对比度悬崖隐患】F7 Worker 私自覆写 `#stage-card` 底色，使珊瑚色 `✱` 对比度跌至 `2.58:1`（距报错红线仅 `0.08`！）
- **实测证据**：对本次产物运行 `verify-report.mjs` 发现，F1/F5 中 `#FAF9F5` 上的珊瑚色 `✱` 对比度为 `3.11:1`，而 **F7 因 Worker 追加了 `#stage-card { background: #ECE3D4; }`，对比度骤降至 `2.58:1`**！
- **风险**：`verify-report.mjs:242` 设有硬门禁 `ratio < 2.5` 直接升级为阻塞级 Error 触发 `verify` 模型返工！F7 此次仅以 `0.08` 的微弱余量侥幸逃过一轮返工，同时造成了 F6→F7→F8 卡片底色闪烁。
- **修复**：在 `frame_html.py` `_normalize_frame_html()` 中，当帧含共享舞台 `#stage-card`（`class="clip hf-stage-card"`）时，自动剥离骨架首条 `#stage-card` 规则之后由 Worker 重复声明的 `#stage-card { ... background / background-color ... }` 覆写声明，确保全片 `#stage-card` 底色 100% 像素锁定。

### 3. 【F4 多行打字光标滞留根因】Worker 对第 2/3 行传 `caretEl=null` 并手动重开第 1 行 `#caret1`
- **源码核实**：检查 `04-step-one-paste.html` `<script>` 确认，骨架微运行时 `__hf.type(tl, textEl, caretEl, str, at, dur)` 本身在 `at + d + 0.15` 正确隐藏了 `#caret1`；但 F4 Worker 对 `#line2`/`#line3` 调用了 `__hf.type(tl, "#line2", null, ...)`，随后又手写了 `tl.set("#caret1", { autoAlpha: 1 }, 2.15)` 让第 1 行末尾光标一直闪到 `5.35s`。
- **修复**：在 `frame-worker-card.md` 的 `__hf` 微助手说明中补充半行契约：多行顺序打字时，每行传入各自的跟行 caret（`#caret1`/`#caret2`/`#caret3`），禁止前一行打完后重开旧行 caret。

### 4. 【`verify` 底线耗时结构拆解】机械门禁与视觉门禁已并行，消除返工后底线为 `~31s`（其中 `snapshot` 占 `~24s`）
- **核查结果**：`scripts/verify-all.mjs:305-342` 默认开启 `HTMLVIDEO_VERIFY_PARALLEL=1`，并发运行 `verify-report.mjs`（`~5s`）与 `visualGateAsync`（`midpoints` + `npx hyperframes snapshot` + `verify-pixels.py` 共 `~26s`）。
- **算账澄清**：本次 `verify: 63.7s` = `prepare(5.0s) + R1_fail_abort(5.0s) + Claude_fix(27.8s) + R2_parallel(26.0s)`。根治 `Space Grotesk` 后，`verify` 将一轮直过，稳定降至 **`~31.0s`**（立省 **`32.8s`**）。至于剩余 `26s` 中的 `npx hyperframes snapshot`（CLI `0.7.76` 单浏览器串行 seek 9 帧，无 `--workers` 参数），属于后续工具链升级可继续深挖的二期空间（可再省 `~12–15s`）。

### 5. 【成片音频完整度盲区】`audio_aiflow.mjs` 当前硬编码仅跑 TTS，BGM 与 SFX 全片静默
- **源码定位**：`skills/media-use/audio/scripts/audio_aiflow.mjs:90-91` 注释了 `only = "tts,bgm,sfx"`（注释写明“先解决 tts 问题，后续再解决 bgm 和 sfx 问题”），导致 `audio_meta.json` 中 `bgm: null, sfx: []`，成片 MP4 仅有干声配音，无背景音乐与转场音效。
- **建议**：保持当前 `STORYBOARD.md` 的 `music:` 与 `- sfx:` 契约不动（消耗极小且保证数据结构向后兼容），将 **BGM/SFX 重新启用** 与 **`HYPERFRAMES_TTS_CONCURRENCY` 并发提升（`2 → 4`）** 合并列为“上线前音频子系统专项”。

---

## 四、完整分级执行方案（可直接按此实施）

### P0 级（必做：修复 2 处上轮漏改 + 斩断 `68.9k` 字体返工链 + 消除自检误杀与二次重试）

#### P0-1：补齐 `BRIEF.md` `voice:` 通路（`storyboard` `effort` 经评估耗时有限，保持原样暂不调整）
- **涉及文件**：
  - `htmlvideo_task.py`（L255–271）
- **具体改动**：
  1. `htmlvideo_task.py:255`：在 `step_init(...)` 调用中补传 `voice=f"{modelcat}|{modelname}".strip("|") or None`，使 `BRIEF.md` 真正写入 `voice: english|<name>`，激活 `storyboard_contract.py` 中已实现的 `VOICE_WPS_OVERRIDES`。
  2. **决策记录（不改）**：`html_utility/claude_cli.py:49-60` 的 `"storyboard"` profile 维持原配置 `"effort": "high"`、`"thinking": "16000"`、`"max_output": "16000"` 不动（当前仅 `25.5s`、`1,897` thinking tokens，收益有限，优先保脚本质量；如需临时调优仍可通过 `HTMLVIDEO_CLAUDE_STORYBOARD_EFFORT=medium` 覆盖）。

#### P0-2：四层闭环根治非预设字体（`Space Grotesk`）引发的 `verify` 盲读返工黑洞
- **涉及文件**：
  - `skills/aiflow-build-frame-html/sub-agents/frame-worker-card.md`（**同步 `.claude/skills/...`，严控文件总字节 `≤ 8,000`**）
  - `scripts/lib/fonts.mjs`
  - `scripts/verify-report.mjs`
- **具体改动**：
  1. **源头清毒（`frame-worker-card.md:27`）**：删除写死的 `use Space Grotesk bold uppercase`，改为紧凑表述（不增字节）：
     > `- **Uppercase hero words.** For all-caps 1–2 word storyboard tokens (e.g. "BUY?", "DECIDE"), use the frame.md sans/body family bold uppercase (never invent off-ramp fonts like Space Grotesk; honor any "no uppercase serif" rule) — decide once.`
     *(同时在 `__hf` 说明行顺手补半句：`pass per-line carets for multi-line __hf.type; never re-show an earlier line's caret`，一并解决 F4 光标滞留)*。
  2. **确定性降级（`scripts/lib/fonts.mjs` `pruneHtml` / `planFile`）**：
     - 新增孤儿主位字体降级逻辑（受环境变量 `HTMLVIDEO_FONT_PRUNE_PRIMARY` 控制，默认 `"1"` 开启，`=0` 回退原行为）：
       - 当 `allowPrune` 为真且 `i === 0` 的字体 `n` 满足 `dropName(n)`（既不在 `frame.md`、也无 `@font-face`/Google `@import`/CLI 内置别名）时：
         - 若同一 `font-family` 栈后续项（`i > 0`）中已存在至少一个有效非通用字体（属于 `frameSet` 或 `covered`），直接剔除 `i === 0`（如 `"Space Grotesk", "Inter", sans-serif` → `"Inter", sans-serif"`）；
         - 若后续项仅有通用族（如 `"Space Grotesk", sans-serif`），则按末尾通用族匹配替换：`monospace` 优先取 `frameFamilies` 中含 `mono`/`code` 的族，否则取 `frameFamilies[0]`（若 `frameFamilies` 非空），彻底把 `unresolved` 降为 `0`！
  3. **诊断路径补全（`scripts/verify-report.mjs:157`）**：
     - 将 `const file = rel(f.file || "?");` 修正为 `const file = rel(f.file || f.sourceFile || "?");`，彻底修复 `checkJson.lint.findings` 复用模式下所有 lint 错误文件名变 `?` 及 `known-failures.mjs` `fontActionLines` 失效的问题（**保持 `verify` profile 禁用 `Grep` 不变**）。

#### P0-3：修复 `frame-selfcheck.mjs` 2 处正则缺陷 + 扩展 `frame_html.py` 确定性前置自愈
- **涉及文件**：
  - `scripts/frame-selfcheck.mjs`
  - `html_utility/frame_html.py`
- **具体改动**：
  1. **`frame-selfcheck.mjs:850`（修复 `07#2` 数组 `tl.set` 误杀）**：
     - 在 `isHiddenAtZeroInJs(sel)` 中，除匹配单字符串 `tl.set("#a", ...)` 外，同步支持匹配数组目标 `tl.set(["#a", "#b", ...], { ... }, pos)`，提取数组内所有引号选择器字符串比对 `candidates`。
  2. **`frame-selfcheck.mjs:357, 367`（修复 `0.55` 被 `0\b` 误判为 `0`）**：
     - 将两处 `/\b(?:autoAlpha|opacity)\s*:\s*0(?:\.0+)?\b/` 统一修正为 `/\b(?:autoAlpha|opacity)\s*:\s*0(?:\.0+)?(?![.\d])/`（与 L869 口径对齐）。
  3. **`frame_html.py` `_normalize_frame_html()` 新增 3 项零风险确定性自愈**：
     - **自愈 A（消除 `08#1` 类容器误加 `aria-hidden` 重试）**：对 `<template>` 内非骨架（无 `data-skeleton="stage"`）、非 `.bg` 的块级容器标签（`div|section|article|main|aside|header|footer`），若带 `aria-hidden="true"` 且内部含子标签或可见文本，直接剥离 `aria-hidden="true"`（交还给 `hyperframes check` 做正常布局检查，免去整轮模型重试）。
     - **自愈 B（消除 `03#1` 类延迟非退场 `fromTo` 漏参重试，防二次碰撞）**：扫描内联 `<script>` 中 `pos > 0` 的 `tl.fromTo(target, fromVars, toVars, pos)`，若 `fromVars` 含可见 `autoAlpha/opacity`（`> 0`）且非干净退场（或带 `0 < alpha < 1` 脉冲初态如 `0.55`）且缺少 `immediateRender: false`，自动向 `toVars` 注入 `immediateRender: false`，**同时若该简单选择器未在 CSS 或 `t=0` 隐藏，自动在首个 tween 前补一行 `tl.set(target, { autoAlpha: 0 }, 0);`**。
     - **自愈 C（锁定共享舞台 `#stage-card` 底色，根治 F7 底色闪烁与 `2.58:1` 对比度风险）**：当 HTML 含有 `id="stage-card"` 且首条 `#stage-card { ... }` 规则已定义 `background` 时，自动剔除后续重复 `#stage-card { ... }` 块中的 `background` / `background-color` 属性（保留 Worker 写的 `gap` / `text-align` 等内部排版辅助属性）。

---

### P1 级（高 ROI：修复千帆多副本缓存分流 + 压降单帧长尾思考与对冲误触发）

#### P1-1：`frame_html` 与 `visual` Phase B 引入微错峰投递（Stagger），挽回 `~44k` Uncached Input
- **涉及文件**：
  - `html_utility/frame_html.py`（L358, L1781–1795）
  - `html_utility/visual.py`（L1547, L1613–1626）
- **具体改动**：
  1. **`frame_html.py`**：
     - `DEFAULT_PREFIX_WARMUP_SECONDS` 保持 `3.0–3.5s`（实测 CLI 启动 `0.9s` + Prefill `1.2s` = `2.1s` 即可热好种子副本）；
     - 新增 `FRAME_HTML_STAGGER_ENV = "HTMLVIDEO_FRAME_HTML_STAGGER_SECONDS"`（默认 `DEFAULT_LAUNCH_STAGGER_SECONDS = 0.35`）：在 `idx >= 2` 每次 `submit()` 前执行 `wait(list(running), timeout=stagger_s, return_when=FIRST_COMPLETED)`（或 `time.sleep(stagger_s)`），避免 8 个请求在 60ms 内撞击网关触发跨副本溢出。总投递跨度仅 `+2.4s`，预期首轮缓存命中率从 `5/8` 提升至 **`7/8–8/8`**（省 `~15k–20k` uncached input）。
  2. **`visual.py`**：
     - 将 `HTMLVIDEO_VISUAL_WARMUP_SECONDS` 默认值从 `0.0` 调为 **`1.8`**（`visual` 提示词仅 `~5k` tokens，Prefill 更快），并新增 `HTMLVIDEO_VISUAL_STAGGER_SECONDS`（默认 **`0.25`**）。
     - 时间账本：`visual` Phase B 单帧耗时 `7.5s–24.0s`（中位数 `11s`），`1.8s` 预热 + `7 × 0.25s = 1.75s` 错峰仅增加墙钟 **`~1.8–2.5s`**，即可让后续 8 帧命中 `11,226` 字符共享前缀缓存，**单任务净省 `~20k–24k` uncached input**！

#### P1-2：软性压降 `frame_html` 单帧长尾思考（严守 `48000` 上限不动）+ 微调 Hedge 阈值至 `110s`
- **涉及文件**：`html_utility/frame_html.py`（L352, L960–1025）
- **具体改动**：
  1. **保持 `claude_cli.py` 中 `frame_html` 的 `thinking="48000"` / `max_output="48000"` 绝对不动**（防止重蹈 `28000` 50% 截断覆辙）。
  2. **升级 `frame_html.py` 近因 `Thinking discipline` 禁令**（针对本次 JSONL 抓到的 `F1/F2/F9` 真实长思考模式）：
     - 显式禁止在 `<thinking>` 中做 `1cqw = 10.8px` / `chars * 0.44 * px` 字符宽度手算（交给 CSS Flexbox / `max-width: 100%` 自适应）；
     - 显式禁止在 `<thinking>` 中预先草拟完整 CSS 规则块或 GSAP 代码行（`NEVER draft CSS blocks or GSAP tween code inside thinking — write code once directly inside <template>`）。
  3. **微调 `DEFAULT_HEDGE_AFTER`**：由 `95` 微调至 **`110`**（`HTMLVIDEO_FRAME_HTML_HEDGE_AFTER=110`）。避免在 `95–105s` 正常落盘的复杂帧（如本次 `F9#1` `103.4s`）上白白触发一次已计费却 4 秒即被杀的无效对冲。

---

### P2 级（视觉精致度打磨与护栏加固）

#### P2-1：共享舞台 `isHairline` 模式区分 `done` 与 `active` 视觉层级
- **涉及文件**：`skills/hyperframes-core/scripts/lib/frame-packets-core.mjs`（L1320–1328, L1407–1411，**同步 `.claude/skills/...`**）
- **具体改动**：
  - 当 `isHairline === true` 时，`accentCss` 对 `[data-state="active"]` 保持实心强调色底 `${c[k]}`；对 `[data-state="done"]` 改为柔和浅底（`${c.tile || dimSlotBg}`）+ `border-color: ${c[k]}` + 清晰勾选图标（使“已完成步骤”温润退后，“当前进行步骤”鲜明突出）。
  - 当 `!isHairline`（如 `capsule` 预设）时，保持原有实心多色胶囊逻辑 100% 不变。

#### P2-2：单强调色预设的超纲杂色自检告警/拦截 + 字幕行尾孤立标点清洗
- **涉及文件**：
  - `scripts/frame-selfcheck.mjs`
  - `scripts/captions.mjs`
- **具体改动**：
  1. **`frame-selfcheck.mjs`**：读取同项目 `frame.md` 的 `colors:` 块；当项目存在 `frame.md` 时，若帧 CSS 出现距离 `frame.md` 所有声明色号（及黑白灰中性色）RGB 欧氏距离均 `> 60` 的高饱和孤立色号（如本次 F6 的 `#5db872` 亮绿勾），输出 `[FAIL] off-palette hex color "#5db872" violates frame.md palette — use declared accent token (off_palette_color)`（配开关 `FRAME_SELFCHECK_PALETTE=0` 可降级为 WARN）。
  2. **`scripts/captions.mjs`**：在生成最终屏显字幕块文本时，清洗组末尾孤立的破折号与分号（`/\s*[—–;]+\s*$/u` → `""`），消除 `"16:9 or 9:16 —"`、`"no plugins;"` 的行尾视觉噪点。

---

### 上线前统一专项（本轮暂缓，维持现状记录在案）

1. **TTS 并发度提升（`HYPERFRAMES_TTS_CONCURRENCY`）**：当前默认 `2` 跑 9 句需 5 波耗时 `72.1s`，令 `visual` Phase B 空等 `49.1s`。上线前结合网关容量提至 `4–5` 后，预计 `audio` 降至 `~28–32s`，**端到端总耗时立减 `~40s`**。
2. **BGM 与 SFX 音频轨道恢复（`audio_aiflow.mjs:90-91`）**：当前硬编码仅跑 `tts`，上线前恢复 `bgm`（曲库检索/生成）与 `sfx`（19 个内置音效映射）后，成片感染力将再上一个台阶。
3. **`hyperframes snapshot` 并发提速（二期工具链）**：当前 `verify` 视觉门禁的 9 张快照串行耗时 `~24s`，后续升级 CLI 支持并发截图或复用 `check` 浏览器实例可再省 `~12–15s`。

---

## 五、修改文件清单、回滚开关与测试验收矩阵

### 1. 本轮改动文件汇总表

| 优先级 | 文件路径 | 核心改动摘要 |
|---|---|---|
| **P0-1** | `htmlvideo_task.py` | `step_init` 补传 `voice=` 激活慢音色词数校准（`claude_cli.py` `storyboard` 维持 `effort="high"` / `16000` 不动） |
| **P0-2** | `skills/aiflow-build-frame-html/sub-agents/frame-worker-card.md` *(同步 `.claude/skills`)*<br>`scripts/lib/fonts.mjs`<br>`scripts/verify-report.mjs` | ① 移除 `Space Grotesk` 硬编码诱导并补充多行 caret 规范（守住 `≤8000B`）；<br>② `fonts.mjs` 支持主位孤儿字体顺位降级/映射；<br>③ `verify-report.mjs:157` 兼容 `f.sourceFile` 修复 `?` 文件名 |
| **P0-3** | `scripts/frame-selfcheck.mjs`<br>`html_utility/frame_html.py` | ① 支持 `tl.set([...])` 数组选择器并修 `0\b` 正则误判 `0.55`；<br>② `_normalize_frame_html` 新增块容器 `aria-hidden` 剥离、延迟 `fromTo` 双补齐、共享舞台 `#stage-card` 底色防覆写锁定 |
| **P1-1** | `html_utility/frame_html.py`<br>`html_utility/visual.py` | ① `frame_html` 新增 `0.35s` 投递微错峰防多副本分流；<br>② `visual` Phase B 开启 `1.8s` 预热 + `0.25s` 微错峰挽回 `~24k` 缓存 |
| **P1-2** | `html_utility/frame_html.py` | ① 强化禁手算 `cqw→px` 与禁在 `<thinking>` 草拟完整 CSS/JS；<br>② `DEFAULT_HEDGE_AFTER` 由 `95s` 调至 `110s`（严保 `48000` 上限不动） |
| **P2** | `skills/hyperframes-core/scripts/lib/frame-packets-core.mjs` *(同步 `.claude/skills`)*<br>`scripts/frame-selfcheck.mjs`<br>`scripts/captions.mjs` | ① `isHairline` 模式区分 `done`（浅底描边）与 `active`（实心高亮）；<br>② 拦截 `#5db872` 类超纲色号；<br>③ 剥离字幕块末尾孤立 `—` / `;` |

### 2. 新增 / 调整环境变量与一键回滚矩阵

| 环境变量 | 新默认值 | 一键回滚值 | 说明 |
|---|---|---|---|
| `HTMLVIDEO_FONT_PRUNE_PRIMARY` | `1` | `0` | `fonts.mjs` 主位未覆盖孤儿字体自动顺位降级开关 |
| `HTMLVIDEO_FRAME_HTML_STAGGER_SECONDS` | `0.35` | `0.0` | `frame_html` 预热后帧间投递微错峰秒数 |
| `HTMLVIDEO_VISUAL_WARMUP_SECONDS` | `1.8` | `0.0` | `visual` Phase B 首帧前缀缓存预热秒数 |
| `HTMLVIDEO_VISUAL_STAGGER_SECONDS` | `0.25` | `0.0` | `visual` Phase B 预热后帧间投递微错峰秒数 |
| `HTMLVIDEO_FRAME_HTML_HEDGE_AFTER` | `110` | `95` | 避开 `95–105s` 正常复杂帧的贴边无效对冲 |
| `FRAME_SELFCHECK_PALETTE` | `1` | `0` | `frame-selfcheck` 超纲高饱和杂色拦截开关 |

### 3. 单测验证清单与优化后收益预估

1. **自动化单测必过项**：
   - `test/test_frame_packets.mjs`：验证 `frame-worker-card.md` 字节数 `≤ 8,000`、双目录 `skills/` 与 `.claude/skills/` `cmp` 零差异、`isHairline` 下 `done` 与 `active` 样式分离；
   - `test/test_known_failures.mjs` & 新增字体降级单测：验证 `"Space Grotesk", "Inter", sans-serif` 自动降级为 `"Inter", sans-serif` 且 `unresolved = []`，验证 `verify-report.mjs` 对 `sourceFile` 正确输出相对路径；
   - `test/test_frame_html_driver.py`：验证 `07#2` 的 `tl.set(["#s7-minutes", ...], { autoAlpha: 0 }, 0)` 零误报通过 `frame-selfcheck.mjs`，验证 `08#1`（`aria-hidden`）、`03#1`（`0.55` 脉冲环）、`F7`（`#stage-card` 底色覆写）经 `_normalize_frame_html` 后一次直过；
   - `test/test_step_init.py` & `test/test_storyboard_contract.py`：验证 `htmlvideo_task` → `step_init` 端到端在 `BRIEF.md` 写出 `voice:`。

2. **落地后同场景端到端预期指标（TTS 并发仍保持 `2` 时）**：
   - **端到端总耗时**：`339.9s` → **`250–280s` (~4.4m)**（`verify` `-33s` 一轮直过 + `frame_html` 消除重试与长思考 `-30~45s`；待上线前放开 TTS 并发 `4` 可进一步进入 **`210–240s`**）；
   - **LLM Uncached Input**：`230,831` → **`95k–112k` (-52% ~ -59%)**（砍掉 `verify` `-68.9k` + `visual` 预热 `-22k` + `frame_html` 微错峰与零重试 `-35k`）；
   - **LLM Output / Thinking**：`150,272 / 75,924` → **`95k–115k / 45k–60k` (-25% ~ -35%)**；
   - **成片品质**：全片 `#stage-card` 底色零跳变、对比度远离 `2.5` 红线、顶栏步骤推进层次分明、0 超纲杂色、0 字幕错字与尾标点噪点。

---

## 六、实际落地与验收记录（2026-12-02）

### 1. 代码落地完成状态

| 编号 | 实施内容 | 修改 / 新增文件 | 落地状态 |
|---|---|---|---|
| **P0-1** | `step_init` 补传 `voice=` 激活慢音色词数校准（`storyboard` profile 经确认维持 `effort="high"` / `16000` 暂不调整） | `htmlvideo_task.py` | ✅ 已落地（`claude_cli.py` 保持原状） |
| **P0-2** | 清除 `frame-worker-card.md:27` `Space Grotesk` 诱导并补多行 caret 规范（`7,955B ≤ 8,000B`）；`scripts/lib/fonts.mjs` 新增主位孤儿字体顺位降级/映射（`HTMLVIDEO_FONT_PRUNE_PRIMARY=1`）；`scripts/verify-report.mjs:157` 修复 `f.file \|\| f.sourceFile \|\| "?"` | `skills/aiflow-build-frame-html/sub-agents/frame-worker-card.md` *(同步 `.claude/skills`)*、`scripts/lib/fonts.mjs`、`scripts/verify-report.mjs` | ✅ 已落地 |
| **P0-3** | `frame-selfcheck.mjs` 支持数组 `tl.set([...])` 隐藏识别 + 修复 `0(?:\.0+)?(?![.\d])` 边界与 `fromFullOpacity` 洁净退场判定；`frame_html.py` `_normalize_frame_html` 新增容器 `aria-hidden` 剥离、延迟可见 `fromTo` 双补齐（`immediateRender: false` + `tl.set(..., { autoAlpha: 0 }, 0)`）、共享舞台 `#stage-card` 二次 `background` 覆写锁定 | `scripts/frame-selfcheck.mjs`、`html_utility/frame_html.py` | ✅ 已落地 |
| **P1-1** | `frame_html.py` 新增 `DEFAULT_LAUNCH_STAGGER_SECONDS = 0.35`（`HTMLVIDEO_FRAME_HTML_STAGGER_SECONDS`）；`visual.py` 开启 `DEFAULT_PREFIX_WARMUP_SECONDS = 1.8` + `DEFAULT_LAUNCH_STAGGER_SECONDS = 0.25` | `html_utility/frame_html.py`、`html_utility/visual.py` | ✅ 已落地 |
| **P1-2** | `frame_html.py` 强化 `<thinking>` 禁手算 `cqw→px` 字符像素宽度与禁草拟完整代码；`DEFAULT_HEDGE_AFTER` 回调至 `110s`（严保 `48000` 上限不动） | `html_utility/frame_html.py` | ✅ 已落地 |
| **P2-1** | `frame-packets-core.mjs` 在 `isHairline` 模式下拆分 `active`（实心强调色底）与 `done`（瓦片浅底 + 强调色描边 + 强调色 `✓`），`capsule`（`!isHairline`）保持 100% 向后兼容 | `skills/hyperframes-core/scripts/lib/frame-packets-core.mjs` *(同步 `.claude/skills`)* | ✅ 已落地 |
| **P2-2** | `frame-selfcheck.mjs` 新增 `off_palette_color` 高饱和超纲杂色拦截（`FRAME_SELFCHECK_PALETTE=1`）；`scripts/captions.mjs` 新增 `cleanGroupTailWord()` 剥离字幕块末尾孤立 `—`/`–`/`;` | `scripts/frame-selfcheck.mjs`、`scripts/captions.mjs` | ✅ 已落地 |
| **单测** | 新增专项 JS/Python 回归测试并同步更新受新默认值影响的既有断言 | `test/test_6b0fc5df_p0p1p2.mjs`、`test/test_6b0fc5df_p0p1p2.py`、`test/test_frame_packets.mjs`、`test/test_captions_align.mjs`、`test/test_visual_driver.py` | ✅ 已落地 |

### 2. 自动化验收实测结果

| 验证项 | 执行命令 / 范围 | 实测结果 |
|---|---|---|
| **JS / Python 语法检查** | `node --check`（5 份 `.mjs`）+ `python3 -m py_compile`（4 份 `.py`） | ✅ **0 报错通过** |
| **Node.js 全量回归套件** | `test_6b0fc5df_p0p1p2.mjs`、`test_frame_packets.mjs`（含 `card OK 7955 bytes ≤ 8000B`）、`test_captions_align.mjs`、`test_verify_check_parse.mjs` | ✅ **全部 PASS** |
| **Python 回归套件** | `test_6b0fc5df_p0p1p2`、`test_visual_driver`、`test_storyboard_contract`、`test_step_init`、`test_step_storyboard` | ✅ **121/121 PASS（2.96s）** |
| **`skills/` 与 `.claude/skills/` 镜像校验** | `diff -ru` 对比 `frame-worker-card.md` 与 `frame-packets-core.mjs` | ✅ **0 差异（字节一致）** |
| **`6b0fc5df588c5ae7` 真实 9 帧门禁回归** | `frame-selfcheck.mjs` 逐帧扫描 `01..09.html` | ✅ **8/9 PASS（0 误报），精准拦截 `06-step-three-export.html` 的 `#5db872`（RGB dist `130 > 60`）** |
| **`6b0fc5df588c5ae7` 真实字幕端到端回归** | `captions.mjs build` 基于真实 `audio_meta.json` + `STORYBOARD.md` 生成 | ✅ **7/7 ASR 错字全修 + 0 行尾 `—`/`;` 残渣** |

