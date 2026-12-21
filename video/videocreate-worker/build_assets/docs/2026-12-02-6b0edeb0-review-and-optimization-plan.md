# `6b0edeb03d0a3331` 分析结论复核、盲区补充与全链路落地方案（2026-12-02）

> **核验对象**：运行 `6b0edeb03d0a3331`（意图任务 `6b0ede8605c60d4e`，`1080×1920` 竖屏、`code-editorial` 预设、`english|grannny-female` 配音）  
> **交叉核验基线**：`log/htmlvideo_worker.log`、`STORYBOARD.md`、`SCRIPT.md`、`frame.md`、`audio_meta.json`、`compositions/captions.html`、`compositions/frames/01..09.html`、`snapshots/contact-sheet.jpg` 及核心驱动/脚本源码  
> **文档目标**：（1）逐项审校昨日分析结论的准确性与方案隐患；（2）补充昨日未覆盖的 6 项本轮改造根因 + 1 项上线前暂缓项；（3）给出可直接按 P0/P1 分批实施、带环境变量回滚开关与单测矩阵的完整落地方案。

---

## 一、昨日分析结论准确性复核（Review 审计表）

总体评价：昨日报告对**核心耗时拆解、缓存未命中账本、F3 对冲丢弃现象、慢速音色拉长成片、以及 `done:coral` 叉号问题**的数据统计与现象定位**非常扎实（核心数字与日志 100% 吻合）**；但在对照源码深挖后，原报告提出的 6 条优化建议中存在 **6 处关键实现偏差/耦合遗漏**（若按原字面直接改代码，会导致共享舞台失效、状态被吞或误杀正常动画），且在视觉风格、ASR 字幕和并发关键路径上遗漏了 **7 个高价值根因**。

| 昨日结论 / 建议项 | 源码与产物复核结果 | 准确性判定 | 必须修正的技术细节 / 潜在副作用 |
|---|---|---|---|
| **分阶段耗时与缓存账本**<br>总耗时 `707.1s`；`frame_html` 5/8 帧缓存未命中多付 `~32k` uncached input | `htmlvideo_worker.log` 精确吻合：`02/04/09` `cache_read=7168`（`input≈6.1k–6.5k`），`03/05/06/07/08` `cache_read=768`（`input≈12.1k–12.5k`），每帧多付 `6,400` tokens × 5 = `32,000`。 | ✅ **数据完全准确** | **环境变量耦合陷阱**：`visual.py:1547` 与 `frame_html.py:358` 共用同一个环境变量 `HTMLVIDEO_PREFIX_WARMUP_SECONDS`；且 `frame_html.py:1752` 从线程池提交开始计时（含 Bun CLI 启动 `~0.9s`），`1.5s` 实际留给网关 Prefill 仅 `~0.6s`。必须拆分独立环境变量并将 `frame_html` 默认预热调至 `3.5s`（`visual` 保持 `0.0s`）。 |
| **建议 1：`done:coral` 显示 `×` 修复**<br>改 `frame-packets-core.mjs:1312-1313` 为仅 `data-state="warn"` 显示 `×` | 定位准确，但**只改 CSS 无法闭环**，源码存在 **3 处跨文件耦合**。 | ⚠️ **根因准，改法漏 2 处耦合** | 1. `frame-packets-core.mjs:1097` `parseSlotStates()` 当前写死 `st === "done" \|\| st === "active" ? st : "dim"`，若不放行 `"warn"`，`[warn:coral]` 会被静默吞成 `dim`；<br>2. 缺少 `.hf-stage-slot[data-state="warn"]` 底色与 `.hf-stage-dot { display: none }` 规则；<br>3. `html_utility/visual.py:541-543, 575-576` 提示词仍在教模型写 `done:coral` 表示 `<warning_accent>`，必须同步改为 `warn:<warning_accent>`。 |
| **建议 2：竖屏禁用 `left-rail-right-card`**<br>强制改走 `top-bar-center-card` | **枚举名写错 + 竖屏 `cqw` 缩放二次缺陷**！ | ❌ **直接按原名改会破坏舞台** | 1. **枚举名错误**：`visual.py:50-55` 与 `frame-packets-core.mjs:1083-1088, 1285` 中合法枚举名为 **`top-stepper-center-card`**（无 `top-bar-center-card`，写错会落入 `else { return null; }` 导致共享舞台彻底丢失）；<br>2. **竖屏尺寸塌缩**：即便切到现有的 `top-stepper-center-card`，其 `#stage-card { width: 64cqw }` 在竖屏仅 `691px` 宽（左右白白浪费 `36%` 宽度），且 `.hf-stage-title` (`1.05cqw = 11.3px`)、`.hf-stage-slot` (`1.12cqw = 12.1px`) 按 `1920w` 设计，在 `1080w` 竖屏缩水 44% 成“蚂蚁字”！必须为 `height > width` 定制竖屏版 `top-stepper-center-card` CSS（`88cqw` 宽卡 + `2.2cqw` 字号）。 |
| **建议 3：`_extract_template_html()` 续写兜底**<br>缺失开头 `<template>` 时自动补齐包裹 | 精确复现：`03#1-hedge` 耗时 `178.6s`、输出完整 `<div id="root"...>...</script>\n</template>`，仅因 `claude --print --output-format json` 自动续写只返回最后一段文本而丢掉首行 `<template>`。 | ⚠️ **方向正确，但需防中段切分与超时悬崖** | 1. 若 `max_tokens` 切分点落在 `<div id="root">` 内部而非 `<template>` 之后，`payload["result"]` 会丢失前半截 DOM，单靠正则补 `<template>` 无法恢复——需在 `claude_cli.py` 增加会话 JSONL 多段 `text` 拼接兜底；<br>2. `03#1-hedge` 在 `effort=low` 下仍思考了 `22,368` tokens、耗时 `178.6s`（距 `HEDGE_TIMEOUT=180s` 仅差 `1.4s`！），需同步将 `HEDGE_MAX_OUTPUT` 从 `24000` 提至 `32000`、`HEDGE_TIMEOUT` 提至 `240s`、`HEDGE_AFTER` 从 `120s` 前移至 `95s`。 |
| **建议 5：治理 `frame_html` / `storyboard` 思考膨胀**<br>禁心理自检清单、禁逐词编号数词 | `storyboard` 烧掉 `13,207` thinking tokens（占 `15,010` 输出的 `88%`，距 `16,000` 截断上限仅差 `990` tokens！）；`F3#1` 烧满 `48,000` 截断。 | ⚠️ **漏掉了 `storyboard` 的 `effort="high"` 主因** | 核查 `claude_cli.py:38-123` 发现：`intent`/`visual_design`/`visual`/`frame_html`/`verify` 已全部降为 `effort="medium"`，**唯独 `storyboard` 仍残留 `effort="high"`**！在 `arc` 与词数预算已由 Python 预填的前提下，`effort="high"` 是引发 92.8s 过度推演的首要参数根因，应同步降为 `effort="medium"`。 |
| **建议 6a：按音色 WPM 动态缩放词数预算**<br>`grannny-female` 缩放至 `~100` 词 | 146 词 ÷ `86.7s` ≈ `101 WPM`（`1.68 wps`），较默认 `2.35 wps` 慢 28.5%。 | ⚠️ **缺少数据通路 + 不宜过度砍词** | 1. **通路缺失**：`SCRIPT.md` 由 `STORYBOARD.md` 确定性派生，词数预算在 `storyboard_contract.py:compute_pacing_budget()` 计算，但 `htmlvideo_task.py:255` (`step_init`) **根本未把 `modelcat\|modelname` 写入 `BRIEF.md`**，`storyboard` 阶段目前拿不到音色信息！<br>2. 若硬砍到 100 词（每帧仅 ~11 词），信息密度损失过大；建议打通 `BRIEF.md` `voice:` 字段后按 `~1.75 wps` 温和缩放至 `~108–118` 词（成片控制在 `~63–68s`）。 |
| **建议 6b：补 `card_morph_empty_gap <= 0.15s` 门禁** + F9 `back.out` 违约 | F9 在 `2.95s` 淡入 `#09-paste-pick-export-cta`，但子元素在 `3.28s`/`3.42s` 才显现，致中点 `3.187s` 抓拍到纯白空框。 | ⚠️ **`<=0.15s` 全局一刀切会误杀，且漏了上游配方污染** | 1. **误杀风险**：开场（`t < 1.0s`）卡片与标题存在 `0.2–0.4s` 错峰属正常编排（`visual.py:1069` 明确允许 `<=0.4s`），`<=0.25s` 严门禁**必须仅限帧中段切换容器（`tCard >= 1.0s`）**，且选择器需覆盖 `card\|panel\|cta\|summary\|modal\|surface`；<br>2. **真正源头**：核查 `09-paste-pick-export.dispatch.md:258-295` 发现，`back.out` 与“容器先落地、内部子元素滞后显现”**完全来自内联 recipe `scale-swap-transition.md` 与 `physics-press-reaction.md` 的示例代码**，且 `frame-packets-core.mjs` 的 `MOTION_BANS` 缺少 `bounce/spring` 冲突裁决！ |

---

## 二、本次深度复核新增发现的 7 项遗漏问题

除昨日报告指出的问题外，通过逐行比对 `frame.md`、`contact-sheet.jpg`、`captions.html`、`verify-pixels.py` 与全量帧 HTML，新定位到以下 **7 个高影响盲区**：

### 1. 【P0 视觉严重违和】共享舞台骨架硬编码 `Capsule/Neobrutal` 粗黑框 + 硬阴影 + 糖果色，跨风格污染 `code-editorial`（F4–F9）
- **现象**：审阅 `contact-sheet.jpg` 第 4–9 格及 `frame-08-at-83.504s.png` 可见，F1–F3 是温润克制的文学纸张风（暖米底 `#FAF9F5`、`1px` 细线、无黑影），到了 F4–F9 突然变成**纯白底 `#FFFFFF` + `3px solid #1E1E1E` 粗黑描边 + `8px 8px 0 #1E1E1E` 漫画风硬投影**；更严重的是，F5 (`05-choose-the-system.html:122-127`) 出现了**亮紫色 `#C9B6F2`、荧光绿 `#C8E870`、蜜桃粉 `#F7B79C`、薄荷绿 `#A8E6CF`** 的糖果胶囊，F9 则出现“粗黑框白盒里套一层米色细线卡”的双层套娃！
- **根因**：
  1. `frame-packets-core.mjs:1140-1158` `parseFrameStageTokens()` 用 `capsule` 预设的 9 色糖果盘（`sky/mint/yellow/lavender/peach/lime/white/outline`）作为默认字典，再将 `frame.md` 颜色合并上去——导致原本严禁第四色相的 `code-editorial` 被注入了 6 种糖果色 CSS 规则（F5 Worker 直接从骨架 `<style>` 中抄走了这些色号）；
  2. `frame-packets-core.mjs:1282-1308` `buildSharedStageMarkupAndCss()` 写死了 `background: ${c.white}; border: 3px solid ${c.outline}; box-shadow: 8px 8px 0 ${shadow}`，完全无视 `code-editorial/frame.md:24-25` 定义的 `borders.hairline` (`1px solid ink@12%`) 与 `shadows.card` (`0 1px 3px ink@8%, 0 4px 16px ink@4%`)。

### 2. 【P0 字幕品牌事故】盲 ASR 转写导致品牌名错拼为 `Columa Studio` 等 6 处字幕错误（远超连字符瑕疵）
- **现象**：逐组核查 `compositions/captions.html:149` 的 55 个字幕组，对照 `SCRIPT.md` 发现 **6 处实质性错误**（昨日仅发现后两处）：
  1. **品牌名拼错（F2 `group-7`）**：`Caluma Studio` → **`Columa Studio`**（且漏掉前句句号，粘连为 `"the timeline Columa Studio"`）；
  2. **人称错位（F4 `group-21`）**：`what you already have` → **`what we already have`**；
  3. **专有词拆散（F4 `group-23`）**：`changelog` → `change log`；
  4. **连字符前多空格（F3 `group-16` & F8 `group-49`）**：两处 `on-brand` 均变成 `on -brand`；
  5. **画幅比例变小数（F6 `group-33` & `group-34`）**：不仅 `9:16` 变成 `9 .16.`，`16:9` 也变成了 **`16 .9`**；
  6. **慢速停顿致断句破碎（F6 `group-36` & `group-37`）**：`no editing timeline.` 被拆成孤立两句 `"No editing."` + `"Timeline."`。
- **根因**：`audio_aiflow.mjs` 调用 `/api/transcribe` 对合成音频做无文本引导的盲 ASR，`scripts/captions.mjs` 直接信任了 ASR 识别出的 `w.text`，完全未使用 `STORYBOARD.md` 中已有的 100% 权威台词 `- voiceover:`！

### 3. 【P1 像素门禁漏检】`verify-pixels.py` 的 `#stage-card` 探针被 1px 空框边线欺骗，放过了 F9 纯白空卡
- **现象**：`scripts/verify-pixels.py:157-193` 原本专门实现了 `_probe_stage_card_interior()` 检测 `#stage-card` 空窗，却对 F9 (`frame-08-at-83.504s.png`) 报了 PASS。
- **根因**：`STAGE_CARD_DIST = 25.0`、`STAGE_CARD_EMPTY_RATIO = 0.0025`（0.25%）。F9 空矩形 `#09-paste-pick-export-cta` 虽然里面一个字都没有，但它的 `1px` 边框（`rgba(20,20,19,0.14)`，与纯白欧氏距离 `38–57 > 25`）外加 `24px` 阴影占了约 `0.87% > 0.25%` 的像素，刚好骗过阈值；而探针**未校验卡内是否存在高对比度墨色/强调色像素（`rgb_dist > 80`）**，且硬编码了 `STAGE_CARD_BG_COLORS = ((255,255,255), (245,245,240))`（一旦切回暖米/瓦片底色还会引发误判）。

### 4. 【P1 Token 解析 Bug】`visual.py` `_tokens_to_prose()` 把 `px: 28, cqw: 1.46` 错拼成 `28cqw`（放大 19 倍）
- **现象**：`STORYBOARD.md:16` 与 `09-paste-pick-export.dispatch.md:187` 写入了 `Type JetBrains Mono: kicker 28cqw / mono-label 26cqw`！
- **根因**：`html_utility/visual.py:1133-1136`：
  ```python
  size = re.search(r'(?:cqw|px):\s*([\d.]+)', m.group(2))
  unit = "cqw" if "cqw" in m.group(2) else "px"
  ```
  当 `frame.md` 写成 `{ px: 28, cqw: 1.46 }` 时，`size` 匹配了排在前面的 `28`，而 `unit` 因字符串含 `"cqw"` 判为 `"cqw"`，拼出荒谬的 `28cqw`（竖屏下高达 `302px`）。

### 5. 【P1 叙事与排版细节】F1 出现 2.2s `"SHIPS IN days"` 语义反转 + F2 Flex SVG 本征宽度撑破右边界 + F7 三胶囊拥挤
- **F1 (`01-ships-in-minutes-launches-in-days.html:165-183`)**：Scene 1 顶部显示 `SHIPS IN`、中部显示 `minutes`；Scene 2 (`2.0s`) 将 `minutes` 切换为 `days`，但顶部 `SHIPS IN` 留到 `4.2s` 才切换为 `RELEASE READY`，导致 `2.0–4.2s`（含中点快照 `3.413s`）画面直读为 **`"SHIPS IN days"`**，与“几分钟发布”的核心论点完全相反。
- **F2 (`02-the-timeline-is-the-problem.html:190-195`)**：并非缺少画布内边距（`.tl02-stage` 已有 `padding: 8cqh 7cqw 18cqh`），而是 `.tl02-fold-svg`（`viewBox="0 0 200 60"`，`height: 14cqw`，未设 `width`）写了 `flex: 1 1 auto`。在 Chromium Flexbox 下，`flex-basis: auto` 取 SVG 宽高比本征宽度 `14cqw × (200/60) = 46.67cqw`，叠加左右节点 `14cqw + 34cqw = 94.67cqw`，直接撑破外层 Grid 的 `86cqw` 安全区贴到画布右边缘！
- **F7 (`07-days-to-minutes.html:93-95`)**：3 个 `white-space: nowrap` 胶囊横向排在 `60cqw`（`648px`）窄卡内，且中点 `4.78s` 第 3 枚胶囊刚启动缩放；升级竖屏 `88cqw`（`950px`）主卡后横向空间增加 **+47%**，可自然容纳。

### 6. 【P1 冲突消解盲区】`detectConflicts()` 未覆盖 `bounce/spring/elastic` 禁令，内联配方反向诱导违约
- **根因**：`frame-packets-core.mjs:760-784` 的 `MOTION_BANS` 仅检测 `3d`、`orbit`、`spin`，未检测 `no bounce / no bouncy springs / no elastic`；当 `visual` 为 F9 选配 `scale-swap-transition` 与 `physics-press-reaction` 时，`frame-packets` 把含有 `ease: back.out(${BOUNCE_FACTOR})` 的代码片段原样内联进 `.dispatch.md`，直接诱导 Worker 写出 `back.out(1.6)`。

### 7. 【暂缓 · 上线前统一调整】TTS 默认并发度 `2` 偏低，令 `visual` Phase B 空等 `39.7s`
- **现象**：`14:52:01` 并行启动 `tts_generate`（`64.5s`）与 `visual_design`（`24.8s`）；Phase A 在 `14:52:26` 即已完成，但因 `Phase B` 依赖 `sync_duration` 写入真实语音时长，被迫空等 TTS 跑完 5 波（`audio_aiflow.mjs:81` `ttsConcurrency = 2`）至 `14:53:05`。
- **决策记录**：**本轮先搁置，保持 `HYPERFRAMES_TTS_CONCURRENCY = 2` 不动**，留待后续上线前结合全局网关容量统一调整。

---

## 三、完整工程落地方案（本轮实施 P0 + P1，TTS 并发移入上线前暂缓项）

### P0 级（必做：修复致命视觉错误、对冲误丢弃、缓存退化与品牌名错字）

#### P0-1：重构共享舞台样式引擎 —— 修复 `done:coral` 叉号 + 自适应预设表面/边框/阴影 + 竖屏 `top-stepper-center-card` 布局
- **涉及文件**：
  - `skills/hyperframes-core/scripts/lib/frame-packets-core.mjs`（同步镜像至 `.claude/skills/hyperframes-core/scripts/lib/frame-packets-core.mjs`）
  - `html_utility/visual.py`
- **具体改造**：
  1. **修复 `done` 与 `warn` 状态解耦（3 处闭环）**：
     - `frame-packets-core.mjs` `parseSlotStates()`（L1097）：将状态白名单扩展为 `st === "done" || st === "active" || st === "warn" ? st : "dim"`。
     - `frame-packets-core.mjs` `buildSharedStageMarkupAndCss()`（L1307–1314）：
       - 删除 `.hf-stage-slot[data-state="done"][data-accent="coral"]` 的两条硬编码覆盖规则（任何 `data-state="done"` 律显示 `.hf-stage-check` ✓）；
       - 新增 `.hf-stage-slot[data-state="warn"] { background: ${resolveAccent("coral", "#E85D4E")}; opacity: 0.95; }`、`.hf-stage-slot[data-state="warn"] .hf-stage-warn { display: block; }`、`.hf-stage-slot[data-state="warn"] .hf-stage-dot { display: none; }`。
     - `html_utility/visual.py`（L532, L541–543, L571–576）：将共享舞台状态说明更新为 `dim | active:<accent> | done:<accent> | warn:<warning_accent>`，明确 `done:<accent>` 永远显示 `✓`，仅在需要表达“失败/反例/驳回”槽位时才显式写 `warn:<accent>`。
  2. **共享舞台表面、边框、阴影与色盘严格对齐 `frame.md`（消除 Neobrutal 跨风格污染）**：
     - `parseFrameStageTokens(frameMd)`：
       - 当 `frame.md` 存在真实 `colors:` 块时，**不再向 `tokens.colors` 混入未声明的默认糖果色**（`sky/mint/yellow/lavender/peach/lime`），仅保留 `frame.md` 声明的色名，防止非糖果预设骨架泄露杂色；
       - 同时解析 `frame.md` frontmatter 的 `borders:` 与 `shadows:`：若检测到 hairline 风格（如 `1px solid` 且无 `outline` 粗描边 token，如 `code-editorial` / `broadside`），将舞台样式设为**编辑部纸张模式（Editorial Hairline Mode）**：
         - 容器底色：`c.tile || c.cream`（锁栏）与 `c.cream || c.white`（`#stage-card`），绝不使用刺眼纯白 `#FFFFFF`；
         - 容器边框与阴影：`border: 1px solid rgba(20, 20, 19, 0.14)` + 柔和暖阴影 `0 1px 3px rgba(20,20,19,0.08), 0 6px 20px rgba(20,20,19,0.05)`（而 `capsule` 等含 `outline` 粗边框预设则保持原有的 `2px/3px solid` + 硬偏移阴影，做到 100% 向后兼容！）。
       - 当激活/完成槽位使用深强调色（如 `coral: #CC785C` 或 `fire-orange`）且亮度较低时，保持高对比度墨色/米色文字与图标描边。
  3. **竖屏（`height > width`）强制禁用 `left-rail-right-card` 并启用竖屏专属 `top-stepper-center-card` 几何参数**：
     - `visual.py` `_build_design_prompt()`（L560–566）：传入 `is_portrait`（由 `preamble` 中 `format: 1080x1920` / `height > width` 判定），在竖屏下明确指示 Phase A 只能从 `top-stepper-center-card`、`center-scorecard`、`none` 中选择（禁止 `left-rail-right-card`）；并在 `_normalize_design_contract()` 中对竖屏下的 `layout: left-rail-right-card` 做确定性改写 → `layout: top-stepper-center-card`。
     - `frame-packets-core.mjs` `richSkeleton()` → `buildSharedStageMarkupAndCss(stageSpec, entry, tokens, dur, { isPortrait })`：
       - 若 `isPortrait && entry.layout === "left-rail-right-card"`，兜底提升为 `"top-stepper-center-card"`；
       - 当 `isPortrait` 为真时，输出**竖屏高屏占比响应式 CSS**：
         - `.hf-stage-lockup`：`left: 6cqw; top: 4.5cqh; width: 88cqw; flex-direction: column; align-items: stretch; gap: 1cqh; padding: 1.4cqh 2.8cqw;`（标题在上一行、3 个步骤槽在下一行等宽横排，避免窄屏单行挤压）；
         - `.hf-stage-title`：`font-size: 2.0cqw`（`~21.6px`，替代原先不可读的 `11.3px`）；
         - `.hf-stage-slot`：`flex: 1; font-size: 2.15cqw`（`~23.2px`），图标 `.hf-stage-check, .hf-stage-warn { width: 2.2cqw; height: 2.2cqw }`；
         - `#stage-card`：`left: 6cqw; top: 17.5cqh; width: 88cqw; min-height: 50cqh; max-height: 62cqh; padding: 3.2cqh 4.2cqw;`（横向宽度从 `648px` 扩展至 `950px` **+47%**，底部止于 `79.5cqh < 83cqh` 字幕安全线）。
     - 同步更新 `scripts/verify-pixels.py` 的 `STAGE_CARD_BOXES`：当图像 `H > W` 时，`top-stepper-center-card` 探针框自动采用 `(0.06, 0.94, 0.175, 0.795)`。

#### P0-2：修复 `frame_html` 续写切分丢弃 Bug + 优化 Hedge 预算与触发时机
- **涉及文件**：`html_utility/frame_html.py`、`html_utility/claude_cli.py`
- **具体改造**：
  1. **层一（`frame_html.py:474-481` `_extract_template_html` 结构化补全兜底）**：
     - 当 `_TEMPLATE_RE` 未命中（缺失开标签 `<template>` 或闭标签 `</template>`），但文本中同时包含合法的 `<div\b[^>]*\bid="root"[^>]*>` 与闭合的 `</script>` 时：
       - 从 `<div id="root"...` 截取至 `</template>`（若无则截取至最后一个 `</script>` 末尾并补 `\n</template>`），前置补齐 `<template>\n`，再交由 `_normalize_frame_html()` 与 `frame-selfcheck.mjs` 做严格结构校验（只有 100% 通过 `frame-selfcheck` 才会采纳，绝不放行残缺半成品）。
  2. **层二（`claude_cli.py` 会话 JSONL 续写拼接兜底，防中段切分）**：
     - 在 `_run_profile()` / `_log_parsed_result()` 中，若 `rc == 0`、`session_id` 存在且 `usage.output_tokens > output_cap`（证明发生了跨 chunk 自动续写），从该 `session_id.jsonl` 中按消息顺序提取所有 assistant `text` 块拼接还原完整输出（覆盖切分点落在 `<div id="root">` 中段的极端场景）。
  3. **层三（`frame_html.py:351-365` 对冲参数调优）**：
     - `DEFAULT_HEDGE_AFTER`: `120` → `95`（正常帧首轮均在 `52–92s` 返回，95s 未落盘已明确进入长尾思考，早启动 25s）；
     - `HEDGE_MAX_OUTPUT`: `"24000"` → `"32000"`（消除 `22k` 思考触发二次续写的开销）；
     - `HEDGE_TIMEOUT`: `180` → `240`（消除 `178.6s` 贴边超时风险）。
- **回滚开关**：`HTMLVIDEO_FRAME_HTML_HEDGE_AFTER=120`、`HTMLVIDEO_FRAME_HTML_HEDGE_MAX_OUTPUT=24000`。

#### P0-3：独立配置 `frame_html` Prefix Cache 预热窗口（`3.5s`）
- **涉及文件**：`html_utility/frame_html.py`、`html_utility/visual.py`
- **具体改造**：
  1. 在 `frame_html.py` 新增专属环境变量 `HTMLVIDEO_FRAME_HTML_WARMUP_SECONDS`（未设时回退 `HTMLVIDEO_PREFIX_WARMUP_SECONDS`，默认常量 `DEFAULT_PREFIX_WARMUP_SECONDS = 3.5`），扣除 `claude` CLI `~0.9s` 冷启动后留给网关 Prefill 充足的 `~2.6s`，稳定换回 8/8 并发帧 `7,168` tokens 缓存全命中（单任务立省 `~32,000` uncached input tokens）。
  2. 在 `visual.py` 新增专属环境变量 `HTMLVIDEO_VISUAL_WARMUP_SECONDS`（默认保持 `0.0s`，避免两个阶段相互干扰）。

#### P0-4：字幕与权威台词确定性对齐（`alignWordsToScript`），根治品牌名与比例错写
- **涉及文件**：`scripts/captions.mjs`
- **具体改造**：
  - 在 `captions.mjs` 构建绝对词流前，读取 `manifest.frames` 中每帧的权威台词 `f.voiceover`（与 `SCRIPT.md` 同源），对每帧 `v.words`（ASR 词序列）与权威分词序列执行 **Needleman-Wunsch 动态规划对齐（按小写字母数字归一化编辑距离评分）**：
    - **1:1 匹配 / 同音替换**（如 ASR `"Columa"` ↔ 原文 `"Caluma"`，ASR `"we"` ↔ 原文 `"you"`）：直接采用原文词面（含句逗标点），完整保留 ASR 的 `(start, end)` 时间戳；
    - **ASR 拆词合并（N:1）**（如 ASR `["on", "-brand"]` ↔ 原文 `"on-brand"`，ASR `["16", ".9"]` ↔ 原文 `"16:9"`，ASR `["9", ".16."]` ↔ 原文 `"9:16 —"`，ASR `["change", "log"]` ↔ 原文 `"changelog,"`）：合并为一个词元，文本取原文，时间戳取 `(first.start, last.end)`；
    - **ASR 粘连拆词（1:N）**：按字符长度比例线性切分 `[start, end]`；
    - **句末断句修复**：句末标点完全继承自 `STORYBOARD.md` 原文（彻底杜绝慢速停顿把 `"no editing timeline."` 误判成 `"No editing."` + `"Timeline."` 两句！）。
  - **安全退化**：设环境变量开关 `HTMLVIDEO_CAPTIONS_ALIGN_SCRIPT=1`（默认开启，`=0` 回退原始 ASR 词流）；若某帧对齐覆盖率 `< 60%`（极端异常），自动回退原始 ASR 词流并做基础连字符/小数正则清洗。

---

### P1 级（高 ROI：压降 `storyboard`/`frame_html` 思考长尾、校准慢音色预算、补齐视觉与自检门禁）

#### P1-1：治理 `storyboard`（92.8s → ~25s）与 `frame_html`（防 48k 自检死循环）思考膨胀
- **涉及文件**：`html_utility/claude_cli.py`、`html_utility/storyboard_contract.py`、`html_utility/frame_html.py`
- **具体改造**：
  1. **`claude_cli.py:49-60`**：将 `storyboard` profile 的 `"effort"` 由 `"high"` 调为 `"medium"`（与其他全阶段对齐；保留 `HTMLVIDEO_CLAUDE_STORYBOARD_EFFORT=high` 一键回退），并将 `"max_output"` / `"thinking"` 微调为 `"20000"`（消除 `15,010 / 16,000` 贴顶截断风险）。
  2. **`storyboard_contract.py:177-180`**：在 `_prompt_footer(text_out=True)` 强化思考禁令：
     > *"Hard no-ops in thinking: NEVER count or number individual words (`Start1 with2...`) — estimate ~15–20 words per body sentence at a glance; NEVER debate blueprint candidates — tag one obvious fit or omit `- blueprint:` (visual Phase A decides blueprints)."*
  3. **`frame_html.py:961-967` & `1017-1024`**：在近因 `target_block` 的 `Thinking discipline` 中显式阻断自检偏执循环：
     > *"NEVER run a mental `Potential selfcheck:` / `Potential issue:` audit loop or line-by-line CSS/JS review in thinking — emit `<template>…</template>` immediately after the <=12 planning bullets; the Python driver runs `frame-selfcheck.mjs` automatically in 0.1s."*
  4. **`visual.py:518-522, 1050-1055`**：将提示词中的硬编码糖果色示例改为引用当前 `frame.md` 调色板角色，避免在 `code-editorial` 帧描述里写出 `"a candy chip slot"` 诱导下游填涂杂色。

#### P1-2：打通 `BRIEF.md` 音色字段 + 按音色基准语速动态校准词数预算
- **涉及文件**：`htmlvideo_task.py`、`html_utility/create_pipeline.py`、`html_utility/init_htmlvideo.py`、`html_utility/storyboard_contract.py`
- **具体改造**：
  1. **打通数据流**：`htmlvideo_task.py:255` → `step_init()` → `init_htmlvideo()` → `create_html_brief()` 新增可选参数 `voice=f"{modelcat}|{modelname}"`，在 `BRIEF.md` YAML frontmatter 中写入 `voice: english|grannny-female`。
  2. **音色语速校准表（`storyboard_contract.py:compute_pacing_budget`）**：
     - 新增 `VOICE_WPS_OVERRIDES: dict[str, float]`（支持环境变量 `HTMLVIDEO_TTS_VOICE_WPS` JSON/kv 覆盖）：
       - `english|grannny-female`: `1.75` words/s（对应实测 `101 WPM` + 句尾留白，60s 目标词数预算自动从 `141` 词收紧至 **`105` 词，区间 `92–120` 词**，帧数 `7–9` 帧，每帧 `12–16` 词，预计成片时长收敛至 **`60–66s`**，连带减少渲染帧数 **~28%**，渲染再快 ~12s！）；
       - 默认未命中音色维持 `en: 2.35` / `zh: 3.9` / `ja: 4.8` 不变。

#### P1-3：根治 F9 切换空窗、`back.out` 禁弹跳违约与像素探针盲区（源头配方 + 冲突裁决 + 双门禁）
- **涉及文件**：
  - `skills/hyperframes-animation/rules/scale-swap-transition.md`（同步 `.claude/skills` 镜像）
  - `skills/hyperframes-core/scripts/lib/frame-packets-core.mjs`（同步 `.claude/skills` 镜像）
  - `scripts/frame-selfcheck.mjs`
  - `scripts/verify-pixels.py`
- **具体改造**：
  1. **源头配方修复（`scale-swap-transition.md`）**：修改核心代码模板，令 `#incoming` 的主标题/主图标与容器同步显现（`TRIGGER + EXIT_DUR - OVERLAP` 或延迟 `<= 0.10s`），禁止等待 `#incoming` 完全落定后再把全部子元素从 `opacity: 0` 唤起。
  2. **自动冲突裁决与 Snippet 清洗（`frame-packets-core.mjs`）**：
     - 在 `MOTION_BANS` 中新增 `bounce` 项：当 `direction` / `frame.md` 声明 `no bounce` / `no bouncy springs` / `no elastic` 时，若帧块或内联 recipe 含 `back.out` / `elastic.out` / `bounce.out` / `spring-pop`，自动写入 `## Resolved conflicts` 裁决（一律改用 `power3.out` / `expo.out` 无回弹减速缓动），并在 `recipeSections()` 中将内联代码片段里的 ``back.out(${BOUNCE_FACTOR})`` 确定性替换为 `"power3.out"`！
  3. **静态门禁精准升级（`scripts/frame-selfcheck.mjs:968-1041`）**：
     - 将 `empty_card_dead_window` 的容器识别正则从 `card|panel` 扩展为 `(?:^|[-_])(card|panel|cta|summary|modal|surface)(?:$|[-_])`；
     - **分级阈值（零误杀设计）**：
       - 开场容器（`tCard < 1.0s`）：维持原有 `> 1.8s` 死窗拦截（兼容正常开场错峰）；
       - **帧中段切换/接棒容器（`tCard >= 1.0s`，如 F9 的 `2.95s` CTA 卡）**：要求首个可见子元素显现滞后 `minChildReveal - tCard <= 0.25s`（拦截 F9 的 `0.33s` 空卡死窗：`card_morph_empty_gap`）。
  4. **像素门禁加固（`scripts/verify-pixels.py:157-221`）**：
     - `_probe_stage_card_interior()` 动态统计 `#stage-card` 内部的主背景色 `card_dom = Counter(...).most_common(1)[0][0]`（替代写死的 `#FFFFFF` / `#F5F5F0`，兼容任意底色预设）；
     - 新增**有效前景对比度校验**：要求 `#stage-card` 内距离 `card_dom` 超过 `75.0`（墨色文字或高饱和强调色）的像素占比 `>= 0.0015`（0.15%），否则判定 `FAIL: #stage-card interior has ghost border only (no readable text/icon pixels)`——100% 拦截 F9 这类仅有 `1px` 浅框而无文字的空白矩形！

#### P1-4：修复 `_tokens_to_prose` `28cqw` 解析 Bug 及 F1/F2 编排与排版护栏
- **涉及文件**：`html_utility/visual.py`、`html_utility/frame_html.py`、`skills/aiflow-build-frame-html/sub-agents/frame-worker-card.md`（同步 `.claude/skills` 镜像）
- **具体改造**：
  1. **`visual.py:1133-1136`**：改为先查 `cqw_m = re.search(r'\bcqw:\s*([\d.]+)', m.group(2))`，命中则输出 `{cqw_m.group(1)}cqw`；未命中再查 `\bpx:\s*([\d.]+)` 输出 `{px_m.group(1)}px`，彻底修复 `kicker 28cqw` Bug。
  2. **F2 横向 Flex `<svg>` 撑破画布护栏（`frame_html.py:1038` & `frame-worker-card.md:34`）**：补充铁律：在 `display: flex` 行内放置带 `viewBox` 的连接线 `<svg>` 时，必须写 `flex: 1 1 0; width: 0; min-width: 0;`（禁止 `flex: 1 1 auto` 按 `viewBox` 宽高比撑爆父容器宽度）。
  3. **F1 语义连贯护栏（`visual.py:1068`）**：补充反差跳切规则：当 Scene 2 在原位将正面词反转为负面词（如 `"minutes"` → `"days"`）时，上方修饰前缀（如 `"ships in"`）必须在**同一时刻**同步隐藏或切换（如切为 `"takes"` / `"launch video"`），严禁残留旧前缀拼出反义错句（`"SHIPS IN days"`）。

---

### 暂缓项（待上线前统一调整，本轮不改代码）

#### 暂缓-1：Caluma TTS 并发度调整（`HYPERFRAMES_TTS_CONCURRENCY`）
- **涉及文件**：`skills/media-use/audio/scripts/audio_aiflow.mjs`（L81）
- **状态**：**已搁置（本轮不修改，保持默认并发 `2`）**。后续上线前结合服务端网关承载策略统一评估与压测调整。

---

## 四、改动文件全景清单与回滚开关矩阵

### 1. 本轮修改文件清单

| 序号 | 文件路径 | 所属阶段 | 核心改动摘要 |
|---|---|---|---|
| 1 | `skills/hyperframes-core/scripts/lib/frame-packets-core.mjs`<br>*(同步 `.claude/skills/...`)* | `packets` / `skeleton` | ① `done` 与 `warn` 解耦；② 按 `frame.md` 适配 hairline/neobrutal 舞台表面与阴影、禁杂色注入；③ 竖屏 `top-stepper-center-card` 高屏占比 CSS；④ `MOTION_BANS` 增加 `bounce` 裁决与 snippet 清洗 |
| 2 | `html_utility/visual.py` | `visual` | ① `warn:<accent>` 提示词同步；② 竖屏禁 `left-rail-right-card` + 后处理兜底；③ 修复 `_tokens_to_prose` `28cqw` 正则 Bug；④ 移除写死的糖果色诱导词 + 增加反转跳切前缀同步护栏 |
| 3 | `html_utility/frame_html.py` | `frame_html` | ① `_extract_template_html` 续写补 `<template>` 兜底；② 独立 `DEFAULT_PREFIX_WARMUP_SECONDS = 3.5`；③ Hedge 调优（`95s` / `32000` / `240s`）；④ 禁 `<thinking>` 心理自检循环 + Flex SVG `width: 0` 护栏 |
| 4 | `html_utility/claude_cli.py` | `storyboard` / `cli` | ① `storyboard` profile `effort: "medium"`, `max_output: "20000"`；② `session_id` JSONL 多段 `max_tokens` 续写文本拼接兜底 |
| 5 | `scripts/captions.mjs` | `captions` | 新增 `alignWordsToScript()` 将 ASR 词时间戳对齐回 `STORYBOARD.md` 权威台词，根治 `Columa Studio` / `on -brand` / `16 .9` / 断句破碎 |
| 6 | `htmlvideo_task.py`<br>`html_utility/create_pipeline.py`<br>`html_utility/init_htmlvideo.py`<br>`html_utility/storyboard_contract.py` | `init` / `storyboard` | ① `BRIEF.md` 写入 `voice: <modelcat>\|<modelname>`；② `compute_pacing_budget()` 支持慢速音色 `VOICE_WPS_OVERRIDES`；③ 提示词禁 `<thinking>` 逐词编号计数 |
| 7 | `skills/hyperframes-animation/rules/scale-swap-transition.md`<br>`skills/aiflow-build-frame-html/sub-agents/frame-worker-card.md`<br>*(同步 `.claude/skills/...`)* | `rules` / `card` | ① `scale-swap-transition` 主内容与容器同步显现；② 规则卡补充 Flex SVG `flex: 1 1 0; width: 0` 规范 |
| 8 | `scripts/frame-selfcheck.mjs`<br>`scripts/verify-pixels.py` | `selfcheck` / `verify` | ① `card_morph_empty_gap`（`tCard >= 1.0s` 时要求子元素 `<= 0.25s` 显现，覆盖 `-cta/-summary`）；② `verify-pixels.py` 动态背景色 + 前景高对比度像素占比校验 + 竖屏探针坐标 |

### 2. 新增 / 调整的环境变量与一键回滚开关

| 环境变量 | 新默认值 | 一键回滚值 | 作用说明 |
|---|---|---|---|
| `HTMLVIDEO_FRAME_HTML_WARMUP_SECONDS` | `3.5` | `1.5` | `frame_html` 首帧 Prefix Cache 独立预热秒数（与 `visual` 解耦） |
| `HTMLVIDEO_VISUAL_WARMUP_SECONDS` | `0.0` | `0.0` | `visual` Phase B 独立预热秒数 |
| `HTMLVIDEO_CLAUDE_STORYBOARD_EFFORT` | `medium` | `high` | 压降 `storyboard` 无效长思考与数词行为 |
| `HTMLVIDEO_CLAUDE_STORYBOARD_MAX_OUTPUT_TOKENS` | `20000` | `16000` | 给 `storyboard` 留足安全余量防贴顶截断 |
| `HTMLVIDEO_FRAME_HTML_HEDGE_AFTER` | `95` | `120` | 单帧慢思考启动瘦身对冲的等待秒数 |
| `HTMLVIDEO_FRAME_HTML_HEDGE_MAX_OUTPUT` | `32000` | `24000` | 对冲单轮输出上限，避免 `24k` 触发二次续写 |
| `HTMLVIDEO_CAPTIONS_ALIGN_SCRIPT` | `1` | `0` | 字幕词面与 `STORYBOARD.md` 权威台词 DP 对齐开关 |
| `HTMLVIDEO_TTS_VOICE_WPS` | 内置表 | `""` | 覆盖特定音色的基准每秒词数（如 `english\|grannny-female=1.75`） |

---

## 五、测试验证矩阵与改造后预期收益

### 1. 自动化单测与门禁验证清单
1. **`test/test_frame_packets.mjs`**：
   - 验证 `[done:coral, active:coral, dim]` 生成的 DOM/CSS 显示 `.hf-stage-check`（✓），仅 `[warn:coral]` 显示 `.hf-stage-warn`（×）；
   - 验证 `code-editorial` `frame.md` 生成的共享舞台使用 `1px` hairline + 暖米/瓦片底色且不含 `#C9B6F2` 等糖果色规则，而 `capsule` `frame.md` 仍保持 `2px/3px` 描边与糖果色；
   - 验证 `canvas = { width: 1080, height: 1920 }` 下 `left-rail-right-card` 自动转为竖屏版 `top-stepper-center-card`（`#stage-card` `width: 88cqw`）。
2. **`test/test_frame_html_driver.py` & `test/test_claude_cli.py`**：
   - 构造 `03#1-hedge` 真实样本（缺失首行 `<template>` 的 `<div id="root"...>...</template>` 及 JSONL 双段续写样本），验证提取成功并通过 `frame-selfcheck.mjs`。
3. **`test/test_storyboard_contract.py` & `test/test_visual_driver.py`**：
   - 验证 `voice: english|grannny-female` 下 60s 预算收敛至 `~105` 词，默认音色仍为 `141` 词；
   - 验证 `_tokens_to_prose()` 对 `{ px: 28, cqw: 1.46 }` 输出 `1.46cqw` 而非 `28cqw`。
4. **新增字幕对齐测试 & 自检门禁回归**：
   - 用 `6b0edeb03d0a3331` 的真实 `audio_meta.json` + `STORYBOARD.md` 跑 `captions.mjs`，断言输出包含 `"Caluma Studio"`、`"what you already have"`、`"on-brand"`、`"16:9"`、`"9:16"` 且无 `"Columa"` / `"on -brand"` / `"16 .9"`；
   - 用 `09-paste-pick-export.html` 原件跑 `frame-selfcheck.mjs` 与 `verify-pixels.py`，断言二者均精准拦截 F9 空卡，且修复后 0 误报通过；
   - 校验 `skills/` 与 `.claude/skills/` 镜像目录 `diff -ru` 零差异。

### 2. 端到端核心指标改善预期（同场景：`1080×1920` + `code-editorial` + `grannny-female`，TTS 并发保持 `2`）

| 核心指标 | 本次 `6b0edeb0` 实测 | 本轮落地后预期 | 核心贡献拆解 |
|---|---|---|---|
| **端到端总耗时** | `707.1s` (11.8m) | **`260–300s` (~4.6m)** | `storyboard` `-65s` + `audio` 自然减词 `-12s`（并发保持 `2`）+ `frame_html` `-270s`（消除 F3 死循环与对冲丢弃）+ `verify` `-35s`（首轮直过）+ `render` `-12s`（帧数回归） |
| **LLM Uncached Input** | `175,980` | **`~92k–102k` (-43%)** | `3.5s` 预热挽回 5 帧缓存未命中（`-32k`）+ 消除 `03#2` 重试与 `verify` 修复轮（`-42k`） |
| **LLM Cache Read** | `62,208` (3/8 命中) | **`~95k–105k` (8/8 命中)** | `frame_html` 首轮并发帧稳定命中 `7,168` 共享前缀缓存 |
| **LLM Output / Thinking** | `253,293 / 194,354` | **`~95k–115k / ~60k–75k` (-55%)** | `storyboard` `effort=medium`（`-10k`）+ 斩断 F3 偏执自检与无效重跑（`-75k`） |
| **成片时长 / 视觉与字幕质量** | `86.7s`；全片 `×` 叉号、粗黑框污染、F9 空窗、`Columa` 错字 | **`60–66s`；0 视觉违和、0 品牌错字** | 音色语速校准 + 编辑部纸张舞台自适应 + 竖屏 `88cqw` 顶栏布局 + 台词权威对齐 |
