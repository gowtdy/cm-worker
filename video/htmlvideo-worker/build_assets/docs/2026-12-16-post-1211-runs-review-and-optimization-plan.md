# 12.11–12.15 视频生成全链路复盘、结论审校（Review）、盲区补充与完整修改方案（2026-12-16）

> **核验范围**：`2026-12-11` 至 `2026-12-15` 期间全部 **4 次完整视频生成任务**（`6b1bf9be9af90096`、`6b1eb7ad3d92e5bc`、`6b20b7cac42c05eb`、`6b20bfc87a6b8c85`）及对应的 **4 次意图识别任务**（`6b1bf9282e2a9309`、`6b1eb77c071af967`、`6b20b7a3043d7704`、`6b20bfaa17ffbc9b`）  
> **对标历史基线**：`2026-12-02` 优化验收运行 `6b0fc5df588c5ae7` 及方案 `docs/2026-12-02-6b0fc5df-review-and-optimization-plan.md`、`docs/claude-cli-skill-profiles.md`  
> **交叉核验数据源**：
> - 系统日志：`log/htmlvideo_worker.log.2026-12-11.log`、`log/htmlvideo_worker.log.2026-12-13.log`、`log/htmlvideo_worker.log`
> - Claude Code & LLM 交互日志：`log/claude/projects/-app-videos-2026-12-1*/**/*.jsonl`（96 个会话）、`log/api-bodies/*.{request,response}.json`（113 对完整出站抓包）、`log/claude-debug.log*`
> - 成片产物与源码：`/app/videos/2026-12-1*/**`（36 份帧 HTML、4 份 `contact-sheet.jpg`、`audio_engine_meta.json`、`caption_groups.json`、MP4）及 `html_utility/`、`scripts/`、`skills/` 核心实现

---

## 一、12.11–12.15 四次运行全链路精确账本（含 12.02 基线对照）

### 1. 端到端耗时、Token 与成片指标总表

全部任务运行于百度千帆 Anthropic 兼容端点（`https://qianfan.baidubce.com/anthropic/tokenplan/personal`，模型 `deepseek-v4.1-flash`），每条视频均含 9 帧：

| 运行批次 | 日期 / Task ID | 主题 / 画幅 / 预设 / 音色 | 总耗时 | init | story | audio | visual | frame_html (尝试) | verify | render | LLM 调用 | Uncached In / Cache Read (命中率) | Output / Thinking (占比) | 成片时长 / 大小 |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| *历史基线* | *12-02 `6b0fc5df`* | *9:16 / `code-editorial` / `skye-female`* | ***339.9s*** | *3.6s* | *25.5s* | *72.1s* | *47.2s* | *108.1s (13)* | *63.7s* | ***41.8s (GPU)*** | *26* | *230,831 / 171,008 (43%)* | *150,272 / 75,924 (51%)* | *64.1s / 5.7MB* |
| **Run 1** | 12-11 `6b1bf9be9af90096` | Buy & Sell Stocks / 16:9 / `capsule` / `voice-lady-female` | **450.1s** | 3.6s | 38.0s | 67.7s | **78.3s** | 112.4s (11) | 76.4s | **93.5s (CPU)** | 24 | 183,029 / 178,432 (49%) | 153,534 / 94,352 (61%) | 63.8s / 9.6MB |
| **Run 2** | 12-13 `6b1eb7ad3d92e5bc` | How Caffeine Works / 9:16 / `code-editorial` / `adamm-male` | **448.5s** | 3.6s | 23.8s | 64.2s | 63.6s | 120.6s (9) | **108.2s** | **82.1s (CPU)** | 22 | 129,390 / 102,400 (44%) | 184,030 / **139,582 (76%)** | 55.0s / 5.5MB |
| **Run 3** | 12-15 `6b20b7cac42c05eb` | 3 Phone Photo Steps / 9:16 / `daisy-days` / `hero-male` | **393.9s** | 4.3s | 26.3s | 61.0s | 36.2s | 113.8s (10) | 74.1s | **93.7s (CPU)** | 22 | 117,789 / 99,840 (46%) | 164,767 / 99,914 (61%) | 62.5s / 8.9MB |
| **Run 4** | 12-15 `6b20bfc87a6b8c85` | LumaMini projector / 16:9 / `creative-mode` / `us-female-bianca` | **428.1s** | 3.5s | 26.5s | 68.0s | 39.4s | **156.7s (13)** | **29.2s** | **126.4s (CPU)** | 24 | 194,644 / 60,928 (**24%**) | 196,618 / 103,618 (53%) | 53.4s / 15.2MB |
| **4次均值** | — | *(另含 4 次 `intent` 均值 3.4s / 1,303 in / 222 out)* | **430.2s** | 3.8s | 28.7s | **65.2s** | 54.4s | **125.9s** | 72.0s | **98.9s** | 23.0 | **156,213 / 110,400 (41%)** | **174,737 / 109,367 (63%)** | 58.7s / 9.8MB |

> **注（统计口径提醒）**：
> 1. `log/stat/skill-timing.py` 扫描 `.jsonl` 时因单轮含 `thinking` + `text` 两条 assistant 记录重复累加 `usage`，显示的 token 数为真实 API 用量的 2 倍；上表采用 `claude_cli.py` 与 `api-bodies/*.response.json` 一致校验的**真实单次 API `usage` 口径**。
> 2. `claude-debug.log` 中的 `cost=$0.44~$0.59/帧` 系 `deepseek-v4.1-flash` 触发 `[claude-code:unrecognized_model]` 后 Claude Code 按 **Opus 兜底单价（$5/M in, $25/M out）** 虚算的数字，不能作为真实账单；真实成本以千帆 Token Plan / DeepSeek 配额消耗为准，主成本驱动项为 **Output（含 63% Thinking）+ Uncached Input**。

---

## 二、上一轮分析结论准确性复核（Review 审计表）

将上一轮初步分析结论与全部底层源码（`claude_cli.py`、`frame_html.py`、`visual.py`、`verify.py`、`frame-selfcheck.mjs`、`frame-packets-core.mjs`、`captions.mjs`、`audio_aiflow.mjs`）及历史调优档案逐项交叉核验后：

- **整体耗时拆解、Token 账本、GPU 退化、TTS 阻塞、7 次自检重试明细、缓存冷启动竞态及 4 张 Contact Sheet 视觉缺陷定位 100% 准确**；
- 但在**根因深度与具体改法**上，复核发现 **5 处关键纠偏 / 历史踩坑禁区**——若不修正直接实施，会踩中 50% 截断重摇陷阱或做重复开发。

| 初版结论 / 建议项 | 源码与抓包深挖复核结果 | 准确性判定 | 必须修正的结论与工程护栏 |
|---|---|---|---|
| **1. Thinking 长尾治理与 Hedge 建议**<br>初版建议：“严控 Thinking 预算至 3k–6k / 下调上限，并开启 `frame_html.py` 中已预埋的 Hedge 机制” | 1. 核查 `api-bodies/*.request.json`：千帆链路实际发送 `thinking: {"type": "adaptive", "display": "omitted"}`，**`MAX_THINKING_TOKENS` 在 adaptive 模式下已被 CLI 剥离（完全无效）**，真实生效的只有 `max_tokens`（输出总上限）与 `output_config.effort`；<br>2. 核查 `claude_cli.py:93-101` 与 `docs/2026-12-02-6b0fc5df` L48：**历史曾将 `frame_html` 上限降至 `28000`，直接引发 50% 首轮触顶截断 + Turn-2 无签名思考失忆重摇**！<br>3. 核查 `frame_html.py:352, 1744`：**`HEDGE` 默认已经是 `True`（开启）**！4 次运行 `hedges=0` 是因为 12.02 刚把 `DEFAULT_HEDGE_AFTER` 调到 `110s`，而 4 次首轮最慢帧为 `87.2s / 113.7s / 108.0s / 99.0s`（`113.7s` 在 `5s` 轮询窗口内刚到即完，未触发）。 | ⚠️ **现象 100% 准，但改法踩历史禁区且开关状态看错** | 1. **严禁下调 `frame_html` 的 `max_output=48000` 安全跑道**；<br>2. 压降长尾思考应走 **Hedge 阈值回调（`110s → 80s`）+ 复杂度分档 `effort`（简单复刻帧/重试帧降 `low`）+ 精简思考负担**；<br>3. `frame_html` 重试（`attempt >= 2`）当前已是修复单条自检错误（实测 thinking 仅 `41–890` tok），可显式指定 `effort="low"` 进一步提速。 |
| **2. ASR 字幕分词瑕疵（`ProGear`、`100` + `-inch`）**<br>初版建议：“在 `captions.mjs` 用 `SCRIPT.md` 原稿做强制对齐校字” | 初版查看的是上游原始转写文件 `audio_engine_meta.json`。复核 4 次运行的最终字幕产物 **`caption_groups.json`** 发现：12.02 已落地的 `captions.mjs` DP 动态规划对齐 **已经 100% 自动修复了这两处**（Run 3 已输出 `"beats the pro / gear photographers"`，Run 4 已输出 `"A hundred-inch cinema"`）！ | ❌ **初版误判（下游已修复），必须剔除重复改造** | `captions.mjs` 的原稿 DP 校字运转非常完美，**无需再改字幕对齐逻辑**。 |
| **3. Run 2（`code-editorial`）暗/亮主题割裂与 F3 大片空白**<br>初版归因：“共享舞台骨架硬编码浅色 `#FAF9F5`，与 `visual_design` 要求的暗色机制帧冲突” | 调取 `api-bodies/57b7dbb8...response.json`（Run 2 F3 模型原始输出）发现更深一层真相：F3 模型其实严格按设计契约写了 `#stage-card { background: #181715; border-color: rgba(250, 249, 245, 0.16); color: #FAF9F5; }`！**真正的直接凶手是 12.02 新增的 `frame_html.py:804` `_lock_stage_card_background()`**——它机械删掉了第二条 `#stage-card` 的 `background: #181715`，却保留了 `color: #FAF9F5` 与内部白色标尺线 `.f3-rule`，**亲手制造了 `#FAF9F5 on #FAF9F5`（1:1 白底白字 + 隐形线条）**，直接导致 `verify` 白烧 53.1s + 10 轮 Edit！ | ⚠️ **方向正确，但漏掉了 `_lock_stage_card_background` 误伤的直接代码根因** | 必须联动修复：<br>1. `visual.py` 在生成 `## Shared stage spec` 时明确约束：**托管在同一 Shared Stage `#stage-card` 上的所有帧必须共享同一卡片明暗表面（不得在同一共享舞台中途跨帧切换深浅底色）**；<br>2. `_lock_stage_card_background()` 若剥离与骨架明暗相反（相对亮度差 `> 0.4`）的深色 `background` 覆写时，必须同步剥离同规则块内的浅色 `color` / `border-color` 或交由 `frame-selfcheck` 拦截，绝不能只删背景留白字！ |
| **4. BGM 与 SFX 全部静默缺失**<br>初版归因：“`bgm: { mode: 'retrieve' }` 在无 HeyGen 凭证时跳过，且 `audio.mjs` 未传 `sfx`” | 核查 `skills/media-use/audio/scripts/audio_aiflow.mjs:90-91` 发现还有第二道硬锁：代码直接注释了 `// const onlyArg = flag("only", "tts,bgm,sfx");` 并写死 `const onlyArg = flag("only", "tts");`（即使 `audio.mjs:176` 传了 `--only tts,bgm` 也会接收 `bgm`，但未传 `sfx`，且无本地曲库 fallback）。 | ✅ **准确，补充第二道代码硬开关定位** | 恢复音频需同时改 `audio.mjs:176`、`audio_aiflow.mjs:91` 并接入本地免鉴权曲库与内置 `bundled-sfx-provider.mjs`。 |
| **5. 无工具单轮调用改用轻量 HTTP 直连替代 `claude` CLI**<br>初版建议：“直接用轻量 HTTP SDK 替代 `claude` 子进程省 1.5s 启动 + 1.2k 系统提示词” | 核查运行环境变量：`ANTHROPIC_BASE_URL=https://qianfan.baidubce.com/anthropic/tokenplan/personal`。千帆 Token Plan 个人订阅接口通常会校验 Claude Code CLI 的客户端指纹（User-Agent / Beta headers / 系统块格式），直接裸换第三方 SDK 存在协议鉴权被拒风险。 | ⚠️ **收益测算准确，需增加网关鉴权兼容前置校验** | 短期 P0/P1 **保持 `claude` CLI 调用链路不变**，通过升级前缀预热（补偿 1.4s CLI 启动耗时）稳拿缓存收益；HTTP 直连列为需先做千帆 Token Plan 抓包兼容验证的独立二期演进项。 |
| **6. GPU/NVML 100% 失败、TTS 并发=2 空等、1 行自检触发整帧重吐、QUIC 大文件超时、1.3GB 抓包日志膨胀** | 全部与日志行号、`render.py`、`audio_aiflow.mjs`、`file_delivery.py` 及磁盘实测 100% 吻合。 | ✅ **100% 准确** | 直接纳入分级执行方案落地。 |

---

## 三、源码级深挖新增的 6 项深层盲区（补充发现）

在逐行复核 36 个生成帧 HTML 与 113 对 API 抓包时，新挖出以下 **6 个此前未揭示的精确代码 Bug**：

### 盲区 1：Run 4 F3 `"AWAITING PHONE"` 叠字逃过所有门禁的精确根因——`#id` / `.class` 选择器错配 + `missing_dom_selector` 检查范围残缺
- **代码铁证**：`compositions/frames/03-tap-to-connect.html`：
  - L44（DOM）：`<div class="t03-wall-empty">AWAITING PHONE</div>`（**只有 `class`，没有 `id`！**）
  - L225（GSAP）：`tl.to("#t03-wall-empty", { autoAlpha: 0, duration: 0.3, ease: "power2.in" }, 2.35);`（**误写成 `#t03-wall-empty`！**）
- **后果链路**：GSAP 找不到 `#t03-wall-empty` 静默空跑 → `"AWAITING PHONE"` 全程保持 `opacity: 1` 钉死在画布中央 → `2.42s` `#t03-mirror` 绿色圆形播放 SVG 浮现后直接盖在文字正上方；又因为播放图标是 `<svg aria-hidden="true">`（非文本节点），`hyperframes check` 的文本碰撞检测完全失明，致使 Run 4 `verify-all` 首次扫描误判全绿 PASS！
- **门禁漏洞定位**：`scripts/frame-selfcheck.mjs:519-525` 其实**已经写好了 `domIds`、`domClasses` 与 `checkStaticSelector()`**，但只对 `__hf.draw(...)` 和 `__hf.type(...)` 做了校验，**漏掉了 `tl.to / tl.from / tl.fromTo / tl.set / gsap.*` 的静态选择器**！对 4 次运行全部 36 帧扫描验证：将该检查扩至 GSAP 调用后，**0 误报、100% 唯一精准命中 Run 4 F3 `#t03-wall-empty`**！

### 盲区 2：Run 4 F6 `06-bedroom-to-backyard` 连续 2 次重试（拖慢关键路径至 `156.5s`）的精确根因——`abs_zero_xpercent_center` 双重误杀 Bug
- **源码定位**：`scripts/frame-selfcheck.mjs:389-411`：
  ```js
  if (hasJsXPercent) { // Bug B1: 全脚本全局布尔值！
    for (const m of allCss.matchAll(/([^{}@]+)\{([^{}]+)\}/g)) {
      ...
      if (/\bwidth\s*:\s*100(?:%|cqw)\b/i.test(decls)) continue; // Bug A: 只豁免了 100%，未豁免 200%/300% 横移世界画布！
      ...
      const referencedInJs = selTokens.some((tok) => ... test(allJs)); // Bug B2: 只要该选择器在 JS 任意位置出现过即报错，根本没看它有没有用 xPercent: -50！
  ```
- **三次尝试还原**（来自 `api-bodies` 原始响应）：
  1. **Attempt 1（94.1s）**：模型按 `spatial-pan-stations` 蓝图写了标准双屏横移画布 `.f6-world { position: absolute; top: 0; left: 0; width: 200%; }` + `tl.fromTo(".f6-world", { xPercent: 0 }, { xPercent: -50 })`（`200%` 宽左移 `-50%` 恰好平移一屏 `100%`，**完全合法**！），被 Bug A 误杀；
  2. **Attempt 2（27.5s）**：模型听话地删掉了 `.f6-world` 上的 `xPercent: -50`，改用 JS proxy 写 `translate`，**但因为同文件其他元素用了 `xPercent: -50`（`hasJsXPercent === true`）且 `querySelector(".f6-world")` 出现在 JS 中（`referencedInJs === true`）**，被 Bug B1+B2 **二次冤杀**！
  3. **Attempt 3（27.6s）**：模型被迫改成 `.f6-world { inset: 0; width: 200%; }` 命中 L400 `inset:` 豁免才侥幸过关。单此一个自检 Bug 就白白浪费了 **55.1s 关键路径墙钟 + 35k tokens**！

### 盲区 3：12.02 新增的 `_fix_delayed_visible_fromto` 为何仍漏掉了 2 次 `fromto_immediate_render_false_unhidden` 重试？
- **源码定位**：`html_utility/frame_html.py:898-901`：
  ```python
  if "immediateRender" in from_arg or "immediateRender" in to_arg:
      continue
  a_m = re.search(r"\b(?:autoAlpha|opacity)\s*:\s*(0?\.[1-9]\d*|1(?:\.0+)?)\b", from_arg)
  ```
- **漏洞机理**：12.02 的自愈逻辑只处理了“模型漏写 `immediateRender: false` 且 `fromVars` 为非零透明度（如 `0.55`）”的场景；而在 Run 1 F5（`05-step-three-the-price`）和 Run 4 F3（`03-tap-to-connect`）中，**模型自己主动写了 `tl.fromTo(".sel", { autoAlpha: 0 }, { ..., immediateRender: false }, pos)`（`pos > 0.15s`），却忘了在 CSS 或 `t=0` 写 `tl.set(".sel", { autoAlpha: 0 }, 0)`**！`frame_html.py` 因看到已有 `immediateRender` 直接 `continue` 放过，随后被 `frame-selfcheck.mjs:889` 拦下触发整帧重生成（占全部 7 次重试的 **29%**，白花 47s + 26k tokens）。

### 盲区 4：Run 1 `visual` Phase B 放行单行 3 Scene + `_normalize_scene_windows` 反向写坏 `Scene 1` 触发 15 轮 `repair` Agent
- **源码定位**：`html_utility/visual.py:1255, 1347, 1433`：
  1. `_diagnose_worker_reply()`（L1255）仅校验 `if not _SCENES_RE.search(text)`（**有 1 个行首 `Scene` 就判 PASS**），而下游 `storyboard-gate.mjs` 硬性要求 **`>= 2` 个行首 `Scene`**；
  2. 当 Run 1 F9 把 `Scene 1 (0.0–1.7s): ... Scene 2 (1.7–3.3s): ... Scene 3 (3.3–5.364s): ...` 挤在同一物理行时，`_normalize_scene_lines()` 未做行内拆分；
  3. 紧接着 `_normalize_scene_windows()`（L1433）用行首锚定正则 `^Scene\s+\d+` 只匹配到 `Scene 1 (0.0–1.7s)`，误判该帧总覆盖 `1.7s < 0.9 × 5.364s`，**自动把 `Scene 1` 终点篡改成了 `0.0–5.364s`**！最终 `storyboard-gate` 报错，拉起 `effort=high, thinking=40000, max_turns=40` 的 `repair` Agent 跑了 15 轮（14 次工具调用、33.8s、138.9k 输入 tokens）才修好。

### 盲区 5：Run 4 F7 `comparison-split` 徽章压标题的几何盲区
- 在 `07-one-device-whole-setup.html` 中，左卡标题 `.f7-card-head`（`"OLD SETUP"`）为 `width: 100%; text-align: center` 的整宽块级盒，而右上角徽章 `.f7-pill-replaced` 写了 `position: absolute; top: 8%; right: -1.5cqw`，恰好盖住 `"OLD SETUP"` 末尾字母 `P`；由于重叠面积占整宽 `.f7-card-head` 矩形比例低于 `hyperframes check` 面积比阈值（且父容器带 `rotateY(6deg)` 3D 倾斜），未能触发 `content_overlap`。
- 对照 `skills/hyperframes-animation/blueprints/comparison-split.md:15`（"A pill `[badge]` lands at each card's **inner edge**... overlapping its card ~15%"），蓝图未写明垂直避让头部标题带（应锚定在卡片中腰 `top: 38%–55%` 或底部，禁止放在 `top < 22%` 标题区）。

### 盲区 6：工程细节瑕疵与单测硬门禁红线
1. **日志缺空格粘连**：`htmlvideo_task.py:218-220` 的启动日志 f-string 漏了 3 处空格（`modelname:{modelname}message:{message}`、`intent_taskid:{intent_taskid}summary:{summary}`），导致日志字段粘连；
2. **重复 `sync_duration` 与同步状态阻塞**：`create_pipeline.py:225` 在 `parallel_tts_visual` 内已执行 `sync_duration`，返回后 `htmlvideo_task.py:303` 又重复跑了一次 `step_sync_duration`；`create_pipeline.py:292` 上报 `VIDEO_FRAME_PACKETED` 仍为同步 HTTP 请求阻塞帧生成线程（其余状态均已改用后台线程 `_report_progress`）；
3. **单测硬红线（改码必守）**：
   - `skills/aiflow-build-frame-html/sub-agents/frame-worker-card.md` 当前已是 **`7,955` 字节**，距 `test/test_frame_packets.mjs` 的 **`≤ 8,000` 字节硬门禁仅剩 45 字节**！任何修改必须精简等长替换；
   - `skills/` 下任何文件改动后**必须字节级同步至 `.claude/skills/`**（单测校验 `cmp` 零差异）。

---

## 四、完整分级修改方案（可直接按此排期实施）

### P0 级：立竿见影的耗时腰斩与致命自检/渲染修复（预计端到端立省 `120–160s`，消除 85% 重试）

#### P0-1：恢复容器 GPU / NVML 硬件渲染通路（立省 `45–80s` / 条）
- **涉及位置**：宿主机 / Docker 容器运行时 + `html_utility/render.py`（L14–42）
- **根因与操作步骤**：
  1. **运维恢复**：当前容器内 `/dev/nvidia1`、`/dev/nvidiactl` 存在但 `nvidia-smi -L` 报 `Failed to initialize NVML: Unknown Error`（宿主机驱动热升级或 systemd cgroup 重载导致容器内 `libnvidia-ml.so` 句柄失效）。重启 `htmlvideo-worker` 容器（或检查宿主机 `nvidia-container-cli info` 与驱动版本匹配）即可恢复 `--gpu --browser-gpu` 渲染（耗时从 `82–126s` 回到 **`37–45s`**）。
  2. **代码加固（`html_utility/render.py:14-42`）**：在 `gpu_available()` 首次失败时，除打 `WARNING` 外，补充检测 `/proc/driver/nvidia/version` 与容器 `libnvidia-ml.so.1` 版本并在启动阶段（`htmlvideo_task.py` 初始化时）输出一次显式告警日志 `GPU_NVML_UNHEALTHY`，便于监控第一时间发现容器 NVML 掉线，避免静默软渲染数日无人察觉。

#### P0-2：提升 Caluma TTS 并发度消除 `visual` Phase B 45s 空等（立省 `35–42s` / 条）
- **涉及文件**：`skills/media-use/audio/scripts/audio_aiflow.mjs`（L81，**同步 `.claude/skills/...`**）及线上环境变量
- **具体改动**：
  - `audio_aiflow.mjs:81` 注释已写明：“Caluma TTS + transcribe 均为远程无状态 HTTP 调用（HMAC 按 text+tstamp 签名，落盘按 line.id 隔离）”。
  - 将默认并发度从 `2` 调升至 **`5`**（保留 `HYPERFRAMES_TTS_CONCURRENCY` 环境变量可一键调回 `2`）：
    ```js
    const ttsConcurrency = Math.max(1, Number(process.env.HYPERFRAMES_TTS_CONCURRENCY) || 5);
    ```
  - **收益**：9 句配音+转写从 5 波串行（`61–68s`）缩减为 2 波（**`~24–28s`**），与并行的 `visual` Phase A（`16–22s`）几乎齐平完成，`visual` Phase B 空等时间从 `~45s` 压缩至 `<6s`。

#### P0-3：修复 `frame-selfcheck.mjs` 与 `frame_html.py` 的 4 类确定性机械问题（消除 6/7 次整帧重吐 + 堵住 Run 4 F3 叠字漏洞）
- **涉及文件**：
  - `scripts/frame-selfcheck.mjs`（L389–411, L505–535）
  - `html_utility/frame_html.py`（L804–955, `_normalize_frame_html`）
- **具体改动**：
  1. **修复 `abs_zero_xpercent_center` 双重误杀（`scripts/frame-selfcheck.mjs:389-411`）**：
     - **豁免宽画布横移轨道**：当 CSS 规则声明了 `width` 为 `> 100` 的百分比或 `cqw`（正则匹配 `/\bwidth\s*:\s*(?:100|[1-9]\d{2,})(?:\.\d+)?(?:%|cqw)\b/i`，如 `width: 200%` / `300%`）时直接 `continue`；
     - **精准绑定目标选择器（消除全局 `hasJsXPercent` 串味）**：不再检查 `sel` 是否在 `allJs` 任意位置出现，而是仅当某个带 `xPercent\s*:\s*-50` 的 GSAP 调用（`tl.to/from/fromTo/set` 或 `gsap.*`）的 **target 参数本身匹配 `selTokens` 且起始 `fromVars` 不含 `xPercent: 0`（区分居中偏移与 `0 -> -50` 镜头横移）** 时才报 `abs_zero_xpercent_center`！
  2. **扩展 `missing_dom_selector` 覆盖全部 GSAP 静态调用 + 前置自动纠偏 `#id`/`.class` 笔误**：
     - **`html_utility/frame_html.py` `_normalize_frame_html()` 新增 `_fix_swapped_id_class_selectors(html)`**：解析 `<template>` DOM 的 `ids` 与 `classes` 集合；扫描内联 `<script>` 中 `tl|timeline|gsap` 的 `.to/.from/.fromTo/.set` 首个静态单选择器字符串参数（如 `"#t03-wall-empty"`）：
       - 若为纯 `#foo` 且 `foo not in ids` 但 `foo in classes`，自动替换为 `".foo"`；
       - 若为纯 `.foo` 且 `foo not in classes` 但 `foo in ids`，自动替换为 `"#foo"`。
     - **`scripts/frame-selfcheck.mjs:525`**：对所有 `(?:tl|timeline|gsap)\.(?:to|from|fromTo|set)\s*\(\s*(["'])([^"'$]+)\1`（及单层字符串数组目标 `\[([^\]]+)\]`）调用既有的 `checkStaticSelector(sel, "GSAP")`，彻底堵死真正缺失 DOM 节点导致的静默失效与残留叠字。
  3. **补齐延迟 `fromTo(..., { autoAlpha: 0 }, { ..., immediateRender: false }, pos)` 的前置自动隐藏（`html_utility/frame_html.py:895-945`）**：
     - 在 `_fix_delayed_visible_fromto()` 中新增分支：当 `pos > 0.15`（非 `0` 起点）、`from_arg` 含 `autoAlpha/opacity: 0`、`to_arg` **已含** `immediateRender: false` 时，若 `t_arg` 是简单静态选择器、未在 CSS 或 `t=0` JS 隐藏、且在 `(0, pos)` 区间内没有針對同一 `t_arg` 的更早 tween，自动加入 `need_hide` 在首个 tween 前注入 `tl.set(target, { autoAlpha: 0 }, 0);`。彻底消灭 Run 1 F5 与 Run 4 F3 这类重试。
  4. **新增 `candy_text_on_light_surface` / `off_palette_color` 前置确定性收敛或重试降档**：
     - 对浅底文字误用亮色（如 `.warn-caret { color: #E85D4E }`），若选择器非胶囊背景且仅设了 `color: <candy_hex>`（无深色 `background`），可在 `_normalize_frame_html`（或重试路径）提示/收敛；同时在 `frame_html.py` 中规定：**凡 `attempt >= 2` 且仅因 `frame-selfcheck` 机械规则重试（非截断），自动注入 `extra_env["CLAUDE_CODE_EFFORT_LEVEL"] = "low"`**，确保即使触发重试也能在 `12–18s` 内极速返回。

#### P0-4：修复共享舞台暗/亮主题冲突与 `_lock_stage_card_background` 误伤（根治 Run 2 53s 返工与空白荒漠）
- **涉及文件**：
  - `html_utility/visual.py`（Phase A Shared Stage 契约提示词，约 L565–615）
  - `html_utility/frame_html.py`（`_lock_stage_card_background`，L804–836）
- **具体改动**：
  1. **源头统一（`visual.py` Phase A 契约）**：在 `## Shared stage spec` 规则中补充硬约束：
     > *"Surface consistency: every frame hosted on a Shared Stage (`F<n>: [...]` not `none`) shares ONE pixel-locked light `#stage-card` surface — NEVER assign dark surface fills (`navy`/`navy-elev`) to frames hosted on the Shared Stage; if a frame requires a full dark stage, set its Shared Stage entry to `none`."*
  2. **防误伤保护（`frame_html.py` `_lock_stage_card_background`）**：当检测到 Worker 在第二条 `#stage-card` 规则中写了深色背景（RGB 相对亮度 `< 0.25`，如 `#181715` / `#252320`）且同时声明了浅色文字 `color`（如 `#FAF9F5` / `#FFFFFF`）时：
     - **禁止“只删 `background` 不改 `color`”**！要么保留该深色 `background`（若允许独立暗卡），要么在剥离深色 `background` 的同时同步剥离该块内的浅色 `color` 与浅色 `border-color`（回退到骨架深墨色 `#141413`），避免人为制造 `1:1` 白底白字崩溃。

---

### P1 级：压降长尾思考、拉升前缀缓存命中率与消灭多轮 Agent 空转（预计再省 `35–55s`，省 `35%–45%` Token）

#### P1-1：严守 `48000` 安全上限前提下，回调 Hedge 阈值至 `80s` + 简单复刻帧分档降 `effort`
- **涉及文件**：`html_utility/frame_html.py`（L352, L1815–1840）
- **具体改动**：
  1. **不动 `claude_cli.py` 中 `frame_html` 的 `max_output="48000"`**（严防 50% 截断重摇）。
  2. **回调 `DEFAULT_HEDGE_AFTER`**：从 `110` 调至 **`80`**（可通过 `HTMLVIDEO_FRAME_HTML_HEDGE_AFTER=110` 一键回滚）。4 次运行数据表明，健康帧在 `43–78s` 内全部落盘；一旦某帧超过 `80s` 仍未输出（说明已陷入 `13k–20k` thinking 泥潭，如 Run 2 `02/07/09`、Run 3 `06/09`、Run 4 `03/05/06`），立即由 `effort="low"` 的轻量对冲请求竞速兜底（实测 `low` 档 `25–30s` 完成），可将单帧封顶耗时稳定控制在 **`~85–95s`** 以内，同时砍掉重试帧上的慢速等待。
  3. **`visual` Phase B 增设 `effort` 环境变量/轻量收束**：在 `visual.py` 工人提示词末尾强化 `Keep thinking brief (<800 words): pick Scene windows and 2-3 catalog rules directly without drafting prose twice`，消除 Run 2 `visual F1`（思考 `6,742` tok / `44.3s`）这类偶发尖峰。

#### P1-2：补偿 CLI 启动开销，提升 `visual` 与 `frame_html` 前缀缓存预热稳定性
- **涉及文件**：
  - `html_utility/visual.py`（L49–50）
  - `html_utility/frame_html.py`（L364–365）
- **根因与具体改动**：
  - 抓包证实 `claude` CLI 进程冷启动本身耗时 `1.2–1.5s`：当前 `visual` `DEFAULT_PREFIX_WARMUP_SECONDS = 1.8` 扣除 CLI 启动后留给千帆网关做 Prefill + KV 缓存落盘的时间仅 `~0.4s`（导致 Run 1 6/9 落空、Run 4 7/9 落空）；`frame_html` `3.5s` 扣除启动后仅剩 `~2.0s`（大并发或网关抖动时如 Run 4 仍出现 5/8 落空）。
  - 将 `visual.py` 默认预热从 `1.8s` 调至 **`3.0s`**、错峰 `stagger` 从 `0.25s` 调至 **`0.35s`**；将 `frame_html.py` 默认预热从 `3.5s` 调至 **`4.8s`**、错峰 `stagger` 从 `0.35s` 调至 **`0.45s`**（均保留既有环境变量一键回滚）。
  - **时间与成本账**：墙钟仅增加 `~1.2–1.5s`（被后续最快帧完全掩盖，对关键路径影响 `<1s`），但可将首轮前缀缓存命中率稳定拉升至 `7/8–8/8`，**单任务稳定省下 `40k–70k` uncached input tokens**。

#### P1-3：`visual.py` 行内多 Scene 自动换行 + 单帧 `>=2 Scenes` 门禁对齐（消灭 15 轮 `repair` Agent）
- **涉及文件**：`html_utility/visual.py`（L1255, L1347）
- **具体改动**：
  1. 在 `_normalize_scene_lines(text)` 最前面增加一行行内切分（在 `_normalize_scene_windows` 之前执行，防止 `Scene 1` 时间窗被误扩）：
     ```python
     # 将挤在同一物理行的 "Scene 1 (...): ... Scene 2 (...): ..." 拆分为独立行
     text = re.sub(
         r"(?<=\S)[ \t]+(?=(?:[-*]+[ \t]+)?(?:\*\*[ \t]*)?Scene[ \t]+[2-9]\d*[ \t]*\()",
         "\n",
         text,
     )
     ```
  2. 在 `_diagnose_worker_reply()`（L1255）中，先对候选文本做上述换行预处理，再将校验升级为与 `storyboard-gate.mjs` 一致的 **`len(_SCENES_RE.findall(norm_text)) < 2`**（返回 `"need at least 2 Scene N (a–b s): lines"`）。即使单帧真只写了 1 个 Scene，也只重跑该单帧 worker（`~10s`、`5k` tok），永不升级到 `34s` + `139k` tok 的全量 `repair` Agent。

#### P1-4：`verify` 第二轮增量快照优化（省 `12–16s` / 次返工）
- **涉及文件**：`scripts/verify-all.mjs`、`html_utility/verify.py`
- **具体改动**：
  - 当前第 1 轮 `verify` 若仅 1 个帧修改（如 Run 1 仅改 `01`、Run 2 仅改 `03/05`、Run 3 仅改 `02`），第 2 轮复扫仍对全部 9 帧重跑 `npx hyperframes snapshot`（串行 seek 9 帧占 `~22–24s`）。
  - 在 `verify.py` 记录本轮被 Edit 修改的帧序号列表，通过 `--dirty-frames 0,2` 传给 `verify-all.mjs`：第 2 轮 `hyperframes check` 仍跑全片（仅 `~4–5s`，确保跨帧转场安全），但 `snapshot` + `verify-pixels.py` **仅重拍被修改的脏帧**并复用其余未改帧的既有 `snapshots/frame-0X-*.png` 重新拼合 `contact-sheet.jpg`！可将返工复扫耗时从 `24s` 压至 **`~7–9s`**。

---

### P2 级：成片视听品质升级与工程健壮性收口

#### P2-1：消除 `comparison-split` 徽章压标题 & 提升稀疏卡片视觉饱满度
- **涉及文件**：
  - `skills/hyperframes-animation/blueprints/comparison-split.md`（L15，**同步 `.claude/skills/...`**）
  - `skills/aiflow-build-frame-html/sub-agents/frame-worker-card.md`（**同步 `.claude/skills/...`，严守总长 `≤ 8,000B`！**）
  - `scripts/verify-pixels.py`
- **具体改动**：
  1. **`comparison-split.md:15`**：明确内侧徽章垂直锚点——`place inner-edge pill badges vertically centered on the card body (top: 42%–58%), NEVER in the top 25% header band where they collide with card titles`。
  2. **控制稀疏卡片**：在 `visual.py` 的总结/CTA 帧提示词中规定：共享舞台 `#stage-card` 内除主按钮/圆点外，必须包含 **1 行简短主标题 + 1 组辅助副标/要点胶囊**（避免 Run 1 F8 仅 4 个无字圆点、Run 4 F5/F9 大卡片内 75% 留白）。
  3. **`verify-pixels.py`**：对 `#stage-card` 增设柔和的稀疏告警/门禁指标（如非 breather 帧 `interior_active_pct < 3.0%` 且 `interior_contrast_pct < 0.8%` 时标记 `sparse #stage-card interior`，先以 `WARN` 观测，稳定后转 `FAIL`）。

#### P2-2：启用免鉴权本地 BGM + 内置 SFX 音频轨道（上线前音频专项闭环）
- **涉及文件**：
  - `scripts/audio.mjs`（L169–176）
  - `skills/media-use/audio/scripts/audio_aiflow.mjs`（L90–91, L250–275，**同步 `.claude/skills/...`**）
- **具体改动**：
  1. 在容器 `/app/assets/bgm/` 预置 5–8 首免版权循环氛围底乐（按 `instructional` / `tech-minimal` / `playful-acoustic` / `upbeat-product` 标签索引）；
  2. `audio_aiflow.mjs:91` 将默认 `onlyArg` 恢复为 `flag("only", "tts,bgm,sfx")`（由环境变量 `HTMLVIDEO_AUDIO_TRACKS` 控制，默认 `"tts,bgm,sfx"`，设 `"tts"` 可秒级回滚纯人声）；当 `!heygenOK` 且 `mode === "retrieve"` 时自动 fallback 到本地曲库匹配 + `-18dB` 自动闪避（ducking），并启用 `bundled-sfx-provider.mjs` 映射每帧 `- sfx:`。

#### P2-3：基础设施与代码整洁度收口
- **涉及文件**：
  - `htmlvideo_task.py`（L217–221, L303–305）
  - `html_utility/create_pipeline.py`（L292–298）
  - `utility/quic_http_transport.py` & 日志清理定时任务
- **具体改动**：
  1. `htmlvideo_task.py:218-220`：补齐 `modelname:{modelname} message:{message}`、`intent_taskid:{intent_taskid} summary:{summary}` 缺失空格；删除 L303 冗余的第二次 `step_sync_duration`（`parallel_tts_visual` 已完成同步并校验 `ret == 0`）；
  2. `create_pipeline.py:292`：将同步 `update_task_status(..., VIDEO_FRAME_PACKETED)` 统一改为异步 `_report_progress(...)`；
  3. **QUIC 大文件超时**：检查 `utility/quic_http_transport.py` 上传超时配置（Run 4 `15.19 MB` 在 `6s` 即触发 `quic_err=timeout` 回退 rsync），建议按文件大小动态放宽超时（如 `max(15, size_mb * 1.5)` 秒），减少无谓的 `6s` 超时等待；
  4. **调试抓包磁盘治理**：`HTMLVIDEO_CLAUDE_DEBUG_REQUEST`（`log/api-bodies/`，现已 **1.3 GB**）增加按天/按容量自动清理（如仅保留最近 7 天或上限 500 MB），或生产稳定后默认设为 `0`、仅异常重试时落盘。

---

## 五、改动文件清单、回滚开关与测试验收矩阵

### 1. 修改文件汇总表

| 优先级 | 文件路径 | 核心修改摘要 |
|---|---|---|
| **P0-1** | 容器运行时 / `html_utility/render.py` | 恢复容器 NVML 句柄使 `--gpu --browser-gpu` 生效；启动期新增 NVML 健康度显式探针日志 |
| **P0-2** | `skills/media-use/audio/scripts/audio_aiflow.mjs` *(同步 `.claude/skills`)* | `HYPERFRAMES_TTS_CONCURRENCY` 默认值由 `2` 提至 `5`，消除 `visual` Phase B 45s 空等 |
| **P0-3** | `scripts/frame-selfcheck.mjs`<br>`html_utility/frame_html.py` | ① `abs_zero_xpercent_center` 豁免 `width > 100%` 横移画布并精准绑定 `xPercent: -50` 目标选择器；<br>② `missing_dom_selector` 扩至全部 GSAP 调用，且 `_normalize_frame_html` 自动纠偏 `#id`/`.class` 互换笔误；<br>③ `_fix_delayed_visible_fromto` 补齐自带 `immediateRender: false` + `autoAlpha: 0` 的 `t=0` 隐藏注入；<br>④ 机械自检重试（`attempt >= 2`）自动降为 `effort="low"` |
| **P0-4** | `html_utility/visual.py`<br>`html_utility/frame_html.py` | ① `visual` Phase A 禁止在同一 Shared Stage 内混排暗色卡片；<br>② `_lock_stage_card_background` 禁止“只删深色背景、保留浅色文字”造成 1:1 白底白字崩溃 |
| **P1-1** | `html_utility/frame_html.py`<br>`html_utility/visual.py` | `DEFAULT_HEDGE_AFTER` 由 `110s` 调至 `80s`（**严守 `max_output=48000` 不动**）；强化 `visual` 简明思考约束 |
| **P1-2** | `html_utility/visual.py`<br>`html_utility/frame_html.py` | 补偿 1.4s CLI 启动耗时：`visual` 预热 `1.8s → 3.0s`（错峰 `0.35s`），`frame_html` 预热 `3.5s → 4.8s`（错峰 `0.45s`） |
| **P1-3** | `html_utility/visual.py` | `_normalize_scene_lines` 自动拆分同行多 `Scene N (...)`；`_diagnose_worker_reply` 对齐 `>= 2 Scenes` 门禁 |
| **P1-4** | `scripts/verify-all.mjs`<br>`html_utility/verify.py` | `verify` 返工轮支持 `--dirty-frames` 增量快照，未改帧直接复用首轮 PNG |
| **P2** | `skills/hyperframes-animation/blueprints/comparison-split.md` *(同步 `.claude/skills`)*<br>`scripts/audio.mjs` & `audio_aiflow.mjs`<br>`htmlvideo_task.py` & `create_pipeline.py` & `quic_http_transport.py` | ① `comparison-split` 徽章禁入顶部 25% 标题区；<br>② 恢复本地 BGM fallback + 内置 SFX；<br>③ 修复启动日志缺空格、删冗余 `step_sync_duration`、异步上报 `VIDEO_FRAME_PACKETED`、放宽大文件 QUIC 超时与清理 `api-bodies` |

### 2. 环境变量与一键回滚矩阵

| 环境变量 | 建议新默认值 | 一键回滚原值 | 作用说明 |
|---|---|---|---|
| `HYPERFRAMES_TTS_CONCURRENCY` | `5` | `2` | Caluma TTS + ASR 并发请求数 |
| `HTMLVIDEO_FRAME_HTML_HEDGE_AFTER` | `80` | `110` | `frame_html` 慢帧启动 `effort=low` 对冲竞速的等待秒数 |
| `HTMLVIDEO_VISUAL_WARMUP_SECONDS` | `3.0` | `1.8` | `visual` Phase B 首帧前缀缓存预热秒数（含 CLI 启动） |
| `HTMLVIDEO_VISUAL_STAGGER_SECONDS` | `0.35` | `0.25` | `visual` Phase B 后续帧错峰投递间隔 |
| `HTMLVIDEO_FRAME_HTML_WARMUP_SECONDS` | `4.8` | `3.5` | `frame_html` 首帧前缀缓存预热秒数（含 CLI 启动） |
| `HTMLVIDEO_FRAME_HTML_STAGGER_SECONDS` | `0.45` | `0.35` | `frame_html` 后续帧错峰投递间隔 |
| `HTMLVIDEO_VERIFY_DIRTY_SNAPSHOT` | `1` | `0` | `verify` 第 2+ 轮仅对修改过的脏帧重跑 `snapshot` |
| `HTMLVIDEO_AUDIO_TRACKS` | `tts,bgm,sfx` | `tts` | 音频子系统启用轨道开关 |

### 3. 回归单测与收益预估

1. **自动化单测必过清单**：
   - `node test/test_frame_packets.mjs`：确认 `frame-worker-card.md ≤ 8,000` 字节，且 `skills/` 与 `.claude/skills/` 全量镜像字节零差异；
   - `python3 -m unittest test.test_frame_html_driver test.test_visual_driver test.test_verify test.test_claude_cli -v`：
     - 新增回归用例 1：Run 4 F6 `.f6-world { left: 0; width: 200% }` + 其他元素 `xPercent: -50` → `frame-selfcheck` 0 误报 PASS；
     - 新增回归用例 2：Run 4 F3 `<div class="t03-wall-empty">` + `tl.to("#t03-wall-empty", ...)` → `_normalize_frame_html` 自动纠偏为 `".t03-wall-empty"`，且无法纠偏的缺失选择器被 `frame-selfcheck` `missing_dom_selector` 精准拦截；
     - 新增回归用例 3：Run 1 F5 / Run 4 F3 `tl.fromTo(".x", { autoAlpha: 0 }, { autoAlpha: 1, immediateRender: false }, 0.6)` → `_normalize_frame_html` 自动补 `tl.set(".x", { autoAlpha: 0 }, 0)` 并一次通过 `frame-selfcheck`；
     - 新增回归用例 4：Run 2 F3 `#stage-card { background: #181715; color: #FAF9F5 }` → `_lock_stage_card_background` 不再制造 `#FAF9F5 on #FAF9F5` 白底白字；
     - 新增回归用例 5：Run 1 F9 单物理行 `Scene 1 ... Scene 2 ... Scene 3 ...` → `visual.py` 自动拆分为 3 行且不篡改 `Scene 1` 时间窗。

2. **量化收益预估对照**：

| 核心指标 | 12.11–12.15 四次实测均值 | 落地 P0 后预期 | 落地 P0 + P1 + P2 后预期 | 核心收益来源 |
|---|---:|---:|---:|---|
| **端到端总耗时 (`htmlvideo`)** | **430.2s (7.2m)** | **265–295s (~4.6m)** | **195–230s (3.3–3.8m, -48%)** | GPU 恢复 (`-55s`) + TTS 并发 5 (`-38s`) + 自检零重试 & 80s 对冲 (`-45s`) + 消除暗卡返工/增量复扫 (`-35s`) |
| **LLM Output Tokens / 条** | **174.7k** *(Think 109.4k)* | **135k–150k** | **100k–120k (-35%)** | 消除 6/7 次整帧重吐 (`-25k`) + 80s 低思考对冲截断 `15k–20k` 思考长尾 (`-30k`) |
| **LLM Uncached Input / 条** | **156.2k** *(命中率 41%)* | **115k–130k** | **78k–95k (-44%)** | 消除 `repair`/`verify` 多轮返工 (`-35k`) + 预热补偿拉满 `visual`/`frame_html` 缓存命中 (`-35k`) |
| **成片视听质量** | Run 2 白底白线崩溃、Run 4 两处叠字漏检、全片无 BGM/SFX | 堵住选择器失配叠字与暗卡白字崩溃 | **全片主题一致、0 图文误叠、人声+BGM+SFX 完整成片** | 选择器静态门禁 + 舞台表面色契约 + 徽章避让规则 + 本地音频 fallback |
