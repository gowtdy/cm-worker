# Case Study：2026-12-18 02:51 视频生成任务（`6b249fe81146b9a4`）Verify 阶段失败深度复盘、结论审校与全链路优化方案

> **案例任务**：
> - **意图识别任务**：`6b249fae92e2f1e4`（`2026-12-18 02:51:27 – 02:51:31`，耗时 `3.8s`，原始输入：`"给我生成一个视频，介绍武汉大学"`）
> - **视频生成任务**：`6b249fe81146b9a4`（`2026-12-18 02:52:25 – 03:07:35`，总耗时 **`910.0s / 15.17 min`**，在 `verify` 第 3 轮修复后以 `too_many_errors=37>3` 硬失败退出）
> - **同日对照成功任务**：`6b24a62f8e4132cb`（`2026-12-18 03:19:11 – 03:26:24`，《美宝美高择校五要素》，60s 目标 / 68.8s 成片 / 9 帧 / `daisy-days`，`verify` 首扫 `28.4s` 零模型介入一次 PASS，总耗时 `433.4s`）
> - **历史对照基线**：`docs/2026-12-16-post-1211-runs-review-and-optimization-plan.md`（12.11–12.15 四次 60s/9 帧运行均值 `430.2s`）
> - **交叉核验数据源**：
>   - 系统日志：`/app/log/htmlvideo_worker.log`（L1–1410, L1435–2024）
>   - Claude Code 调试与出站抓包：`/app/log/claude-debug.log.1`（Verify 窗口 60,962 行）、`/app/log/api-bodies/*.{request,response}.json`（58 个出站请求、52 个完整响应、6 个中途取消请求）
>   - 任务产物：`/app/videos/2026-12-18/userclm17975622680319583/6b249fe81146b9a4/`（`BRIEF.md`、`STORYBOARD.md`、12 份 `compositions/frames/*.html`、`audio_meta.json`、`snapshots/contact-sheet-{1,2}.jpg`）
>   - 核心源码：`html_utility/{verify.py,verify_overlap_autofix.py,frame_html.py,visual.py,claude_cli.py,render.py}`、`scripts/{verify-all.mjs,verify-report.mjs,known-failures.mjs,frame-selfcheck.mjs}`、`scripts/lib/verify-check-parse.mjs`

---

## 一、首轮分析结论准确性审校（Review 审计表）与补充发现

在将首轮分析结论与底层源码、`api-bodies` 原始抓包及 `2026-12-16` 刚落地的优化档案逐项交叉核验后：
- **Verify 失败的核心链路**（`canvas_overflow` 误杀离屏平移舞台、`fixHint` 与防静音守卫死锁、`__other__` 幽灵并发写冲突、`span.spike` 错帧归因、Round 1 门禁短路、Round 3 F7 误改 `padding-bottom` 压入字幕带）以及 **Token/耗时账本、视觉缺陷定位 100% 准确**；
- 同时审校修正了 **4 处需结合网关限制与 12.16 变更背景校准的细节**，并新挖出 **3 项首轮未覆盖的源码级深层盲区**。

| 审校项 | 首轮结论表述 | 源码 & 抓包复核真相 | 审校结论 |
|---|---|---|---|
| **1. 无工具单轮阶段“去 `claude` CLI 直连 HTTP API + 设 `budget_tokens`”** | 建议对 34 次 `--tools ""` 调用绕开 `claude` CLI 直调 HTTP Messages API，并显式传 `thinking: {"type": "enabled", "budget_tokens": N}` 或下调上限 | 1. 线上端点为百度千帆 Token Plan 个人订阅接口（`qianfan.baidubce.com/anthropic/tokenplan/personal`），网关校验 Claude Code CLI 指纹（`x-anthropic-billing-header`、`User-Agent`、`anthropic-beta`），裸换 HTTP SDK 有鉴权被拒风险；<br>2. 千帆网关服务端强制运行于 `adaptive` 思考模式并**剥离 `budget_tokens`**；<br>3. 历史 A/B（12.02）已证实将 `frame_html` 的 `max_output` 从 `48000` 降到 `28000` 会引发 **50% 首轮截断重摇**。 | ⚠️ **需修正落地路径**：<br>① **严守 `frame_html` `max_output=48000` 不下调**；<br>② 短期保持 `claude` CLI 链路，通过**按帧复杂度/模式分档 `effort="low"` + 校准 `HEDGE_AFTER`** 控思考；<br>③ HTTP 直连作为需先过千帆指纹兼容验证的二期演进项。 |
| **2. `frame_html` 80s Hedge 触发原因与作用评估** | 认为日志 `after 80s without a Write` 是因 `text_out=True` 不调 `Write` 导致语义错配，无条件触发 6 次对冲 | `text_out=True` 下 `frame_html.py` 实际按“80s 内 worker 是否完成”判定（`without a Write` 仅为历史残留日志文案）。真正原因是 **12.16 刚按 60s/9 帧视频将 `DEFAULT_HEDGE_AFTER` 从 `110s` 调低到 `80s`**，但在 **300s/12 帧长视频**（单帧 18–33s、12 并发）下，正常 `medium` 帧耗时集中在 `87–108s`，导致 4 个即将完成的主帧被提前 7–25s 误触发无效对冲；且**胜出的 2 个降级对冲帧（F5、F10）恰好制造了本次的 `.luojia-tilemac` lint 错误与中心圆压字视觉缺陷**！ | ⚠️ **现象与浪费测算准确，补齐 12.16 参数变更根因与对冲质量副作用**：<br>`HEDGE_AFTER` 不应一刀切定在 `80s`，应回调至 `100–105s` 或按帧时长/并发度动态放宽，并加固对冲帧自检。 |
| **3. `visual` / `frame_html` 前缀缓存预热机制** | 建议新增“先发 1 个探针请求预热 KV Cache 再并发其余 11 帧” | `visual.py`（预热 `3.0s` + 错峰 `0.35s`）与 `frame_html.py`（预热 `4.8s` + 错峰 `0.45s`）**其实在 12.16 已上线单帧预热**！本次后 10 帧（F3–F12）命中率已达 **100%**（`3,584` / `7,424` tok），**唯独第 2 帧（F2）在两个阶段均差 `~0.5s` 抢跑落空（`cr=0`）**；此外 `09#2` 重试因 `effort` 从 `medium` 切为 `low` 导致前缀缓存键值变化而落空（随后 `09#2` 自身反过来预热了后续 `low` 档对冲帧的 `7,424` 缓存）。 | ⚠️ **微调已有预热参数即可**：<br>无需重构探针机制，只需将 `visual` 预热从 `3.0s → 3.8s`、`frame_html` 从 `4.8s → 5.8s` 即可消除 F2 漏网。 |
| **4. 英文配音、`300s` 时长与 `code-editorial` 预设来源** | 指出与中文受众/武大风景题材错配，建议无指定时自动路由 | 核查 `5d099618` 请求体与 `htmlvideo_task.py:218-237`：用户原始输入仅一句中文 `"给我生成一个视频，介绍武汉大学"`；`duration:300`、`style:code-editorial`、`modelcat:english` 并非 worker 硬编码兜底，而是**上游业务端（`caluma.ai`）在调用 `task_video_create` 时显式传入的表单默认参数**（因 `video_intent` 输出 schema 未返回推荐时长/语种/风格字段）。 | ✅ **完全准确，明确上下游改造边界**：应在 `video_intent` 增加 `suggested_{language,duration,style}` 供上游在用户未手动改表单时自动填入。 |
| **5. 【新增盲区 A】`verify-report.mjs:326` 的 `slice(0, 20)` 截断隐藏了 F4 与 F7 错误** | 首轮观察到 F7 在 Round 3 才被修改并引发新错误，但未揭示为何 Round 2 未修 F4/F7 | Scan 1 共有 **26 条错误**（12 条 `content_overlap` + 14 条 `canvas_overflow`），但 `verify-report.mjs:326` 写死 `printGroup(chk.errors.slice(0, 20))`（末尾仅打印 `…+6 more`）！前 20 条刚好被 F9(11条) + F1(1条) + F3(前8条) 占满，**第 21–26 条（含 F4 全部 2 条与 F7 全部 2 条）被直接截断丢弃**，导致 `verify.py::_split_scan_by_file` 在 Round 2 完全不知道 F4/F7 有错，硬生生把 F7 拖到最后 1 轮（Round 3）才首次派单，零容错暴雷！ | 🆕 **关键新增根因（P0 必改）** |
| **6. 【新增盲区 B】F10 斜体副标压黑圆逃过 `hyperframes check` 的精确几何漏洞** | 首轮从 `contact-sheet-2.jpg` 肉眼发现 F10 文字压黑色中心圆，未展开逃检代码原因 | 核查 `10-research-that-leaves-campus.html`（`10#1-hedge` 产物）：`.rtlc-hub`（黑圆 `z-index: 5`）`top: 40cqh; height: 22cqh`（垂直占 `29cqh–51cqh`）；`.rtlc-subhead`（深色斜体字 `z-index: 3`）`top: 52cqh` 居中锚定（文字上沿约 `49.2cqh` 钻入黑圆底边 `51cqh` 下方）。因黑圆内文字在 `40cqh` 未碰撞，且 `elementFromPoint` 采样 `.rtlc-subhead` 几何中心点（`52cqh > 51cqh`）恰好落在黑圆外 10px，导致 `content_overlap` 与 `text_occluded` 双双漏检！ | 🆕 **关键新增盲区（补齐多点采样/圆环避让）** |
| **7. 【新增盲区 C】269s 长视频下 `verify-report` 单次机械扫描暴涨至 `46–48s`** | 首轮已统计 3 次复扫耗时 `142s` | 对比 60s/9 帧视频单次 `check` 仅 `~5–8s`，本次 269.2s/12 帧视频在**未打开 `visual` 快照门禁**的情况下单次 `verify-report.mjs` 就耗时 `46–48s`（12 次串行 `node frame-selfcheck.mjs` 冷启动 + Chromium 全时间轴逐帧采样 269s × 3 轮 = `142s`）。 | 🆕 **补充长视频扩展性瓶颈定位** |

---

## 二、全链路执行账本与时间轴全景

### 1. 阶段耗时拆解（对照 12.11–12.15 均值与同日 03:19 成功任务）

| 阶段 | 起止时间（02:51 失败任务） | `6b249fe8` 耗时（300s / 12帧） | 同日 `6b24a62f` 耗时（60s / 9帧） | 12.11–15 均值（60s / 9帧） | 关键瓶颈与异常说明 |
|---|---|---:|---:|---:|---|
| `video_intent` | `02:51:27 → 02:51:31` | **3.8s** | 7.0s | 3.4s | 单轮无思考（`tk=0`），正常识别出《武汉大学介绍》 |
| `init` | `02:52:25 → 02:52:28` | **3.5s** | 3.5s | 3.8s | `hyperframes init` + `build-frame.mjs --preset code-editorial` |
| `storyboard` | `02:52:28 → 02:53:28` | **60.1s** | 43.5s | 28.7s | 生成 12 帧 300s 英文分镜（`out=9,083`，其中 `tk=6,074`） |
| `audio (TTS)` *(与 Phase A 并行)* | `02:53:28 → 02:55:12` | **104.0s** | 63.9s | 65.2s | 合成 12 段共 `269.15s` 英文人声；阻塞 Phase B 约 `51.7s` |
| `visual_design` *(Phase A)* | `02:53:28 → 02:54:20` | *(52.3s，被 TTS 掩盖)* | *(12.0s)* | *(~20s)* | `tk=8,054 / out=8,696`（**92.6% 为思考**） |
| `visual` *(Phase B, 12帧并发)* | `02:55:12 → 02:57:04` | **112.0s** | 51.4s *(含Phase A)* | 54.4s | 11 帧在 `8.1–33.3s` 完成；**唯独 F8 烧 `15,894` thinking 独耗 `106.2s`** |
| `packets + captions` | `02:57:04 → 02:57:05` | **0.7s** | 0.5s | 0.6s | 确定性脚本极速完成 |
| `frame_html` *(12帧并发)* | `02:57:04 → 02:59:37` | **152.3s** | 166.3s | 125.9s | 共发 **19 次请求**（1 次 F9 自检重试 + **6 次 80s Hedge，2 胜 4 取消**），关键路径 F5 `152.1s` |
| `verify` *(prepare + 4次scan + 3轮fix)* | `02:59:37 → 03:07:35` | **478.0s (52.5%)** | **28.4s (0 LLM)** | 72.0s | **4 次扫描耗 `148s` + 3 轮 10 个 Claude 会话耗 `330s`**，最终 37 errors 硬失败 |
| `render` | *未进入* | — | **87.4s (CPU软渲)** | 98.9s (CPU) | 同日任务报 `NVML: Unknown Error` 退化 CPU 软渲染（269s 视频软渲预计 >330s） |
| **总计 (`htmlvideo`)** | `02:52:25 → 03:07:35` | **910.0s (15.17m)** | **433.4s (7.22m)** | **430.2s (7.17m)** | **Verify 阶段吃掉全流程一半以上时间并最终导致任务失败** |

### 2. Claude Code 与 `deepseek-v4.1-flash` 交互 Token 全景账本

全流程共产生 **58 次** API 请求（52 次正常返回 `.response.json` + 6 次因对冲竞速被 `kill` 未返回响应体）：

| 阶段 | CLI 会话数 | API 请求数（Turns） | Sum 单会话耗时 | Uncached Input | Cache Read（命中率） | Output Tokens | Thinking Tokens（占比） | 有效可见正文 Tokens |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `intent` | 1 | 1 | 3.3s | 1,264 | 0 (0%) | 204 | 0 (0.0%) | 204 |
| `storyboard` | 1 | 1 | 59.5s | 5,746 | 0 (0%) | 9,083 | 6,074 (66.9%) | 3,009 |
| `visual_design` | 1 | 1 | 51.7s | 5,212 | 0 (0%) | 8,696 | 8,054 (**92.6%**) | 642 |
| `visual` (F1–F12) | 12 | 12 | 308.0s | 29,130 | 35,840 (55.2%) | 44,920 | 39,124 (**87.1%**) | 5,796 |
| `frame_html` *(已完成 13 次)* | 13 | 13 | 802.4s | 75,614 | 74,240 (49.5%) | 149,334 | 103,553 (69.3%) | 45,781 |
| `frame_html` *(被 kill 6 次估算)* | *(6 取消)* | *(6 中断)* | *(331.0s 白跑)* | *(~24,500)* | *(~44,544)* | *(~50,000)* | *(~45,000)* | *(0，全丢弃)* |
| `verify` *(3 轮共 10 会话)* | 10 | 24 *(58 CLI turns)* | 617.6s | **186,584** | 156,416 (45.6%) | **95,849** | **87,475 (91.3%)** | 8,374 |
| **已入账合计** | **38** | **52** | **1,842.5s** | **303,550** | **266,496 (46.8%)** | **308,086** | **244,280 (79.3%)** | **63,806** |
| **含被 kill 真实总消耗（估）** | **44** | **58** | **2,173.5s** | **~328,050** | **~311,040** | **~358,086** | **~289,280 (~80.8%)** | **63,806 (仅占 17.8%)** |

> **关键成本洞察**：全任务真实生成的 Output Token 高达 **~35.8 万**，而最终真正落盘产出的有效正文/HTML/Edit 仅 **6.38 万（17.8%）**——**每产出 1 个有效 Token，伴随消耗了 4.6 个 Thinking 与无效重跑/对冲/返工 Token**。

---

## 三、Verify 阶段失败的 7 大系统级根因深度剖析

### 1. 逐轮演进实录

1. **Prepare + Scan 0（`02:59:37 – 02:59:47`，10s）**：
   - `prepare` 正常完成（`rc=0`）。
   - `Scan 0` 检出 F5（`05-luojia-hill-by-east-lake.html`，由 `05#1-hedge` 生成）存在 1 条 `@hyperframes/lint` 错误：`gsap_fullscreen_overlay_starts_visible`（全屏层 `.luojia-tilemac` 在 `0.00s` 动画前未设 CSS `opacity: 0`）。
   - 因 `lint ok=false`，机械门禁提前返回失败，未展示后续布局问题；**Round 1** 启动单会话（`beb15709`，`4.3s`）补上 `opacity: 0`，**白白耗掉 3 轮修复额度中的第 1 轮**。
2. **Scan 1 + Round 2（`02:59:52 – 03:03:31`，219s）**：
   - `Scan 1`（耗时 `48s`）检出 **26 条阻塞错误**：12 条 `content_overlap`（F9 `#nine-w3` 与字幕重叠 ×9、F9 `#nine-kicker` 与 `span.m-part` 重叠 ×2、以及 **被误归因到 F1 的 `span.spike overlaps span.m-part` ×1**）+ **14 条从 `info` 提升为 `error` 的 `canvas_overflow`**（F3 ×10、F4 ×2、F7 ×2，外加 1 条误归因到 F1）。
   - 因 `verify-report.mjs:326` 截断仅打印前 20 条，**F4 与 F7 的错误被完全隐藏**；又因汇总行 `✗ promoted 14 real canvas_overflow...` 无文件名，`verify.py` 同时拉起了 **`09`、`01`、`03` 与幽灵 `__other__` 四个并发会话**：
     - `09` 会话（`70.8s`，`tk=10,455`）：将 `.motto-stage` 从 `top: 41%` 暴力提至 `top: 6cqh`，消除了字幕重叠但造成画面中段巨幅留白；
     - `01` 会话（`20.7s`）：为莫须有的 F9 `span.spike` 错误强改了无辜的 F1 `.meet-row` / `.spike` 定位；
     - `03` 会话（`19.9s`）：严格照着错误行末尾的 `[hint: ... or mark intentional off-canvas animation with data-layout-allow-overflow.]` 给离屏站点加了 8 个 `data-layout-allow-overflow`；
     - **`__other__` 会话（`170.9s` / 21 turns / `tk=22,876`）**：拿到未过滤的全量 summary，并发读取并尝试修改 `09`、`01`、`03` 三个文件，遭遇 3 次 `<tool_use_error>File has been modified since read`，又对 `03-1893.html` 写入了一套真正隐藏离屏站点的 CSS/GSAP 修改；
     - **收尾连坐回滚**：`03:03:31` 防静音守卫检测到 `03-1893.html` 新增了 `+8 data-layout-allow-*`，**将 `03-1893.html` 整文件回滚至 Round 2 之前，顺带把 `__other__` 写入的正确 CSS/GSAP 修复一并抹除**！
3. **Scan 2 + Round 3（`03:03:31 – 03:06:47`，196s）**：
   - `Scan 2`（耗时 `46s`）：F9 字幕重叠已消，但 **14 条 `canvas_overflow` 原封不动**（F3 ×10、F4 ×2、F7 ×2，其中 F7 `t=134.6s` 的 `span.spike` 再次被误归因给 F1）。此时因错误总数 `14 <= 20`，F4 与 F7 终于首次浮出水面。
   - `verify.py` 拉起 **`04`、`01`、`07`、`03` 与 `__other__` 五个并发会话**：
     - `04`（`7.3s`）与 `01`（`20.2s`）：因 `known-failures.mjs` 的 `canvas_overflow` 摘要仅列出前 4 条（全是 `03-1893.html`），被 `_filter_summary_for_file` 整段滤空，模型只能看到 `[hint: ... data-layout-allow-overflow]`，于是分别加了 `+2` 和 `+1` 个 `data-layout-allow-overflow`；
     - `03`（`103.2s`，`tk=16,280`）：虽收到 `[PREVIOUS EDIT REJECTED BY ANTI-SILENCING GUARD]` 警告，但因警告写着 *"without fixing `<style>` or `<script>` ... adding `data-layout-allow-*` alone is blocked"*，模型苦思 103 秒后在 `<script>` 加了标签注释并给 4 个容器加了 `data-layout-allow-overflow`；
     - **`__other__`（`149.3s`，`tk=22,236`）**：再次并发缩窄 `03-1893.html` 字号与 `max-width`；
     - **收尾三次整文件回滚**：`03:06:47` 防静音守卫将 **`01`（`+1`）、`03`（`+4, style_script_changed=True`）、`04`（`+2`）全部回滚**！
     - **`07` 的致命负优化（`51.1s`，`tk=7,799`）**：为消除顶部 `y=-62` 溢出，在无字幕带红线提示的情况下将 `.stage` 的 `padding-bottom: 17cqh` 改为 **`padding-bottom: 4cqh`**，整体下移 `13cqh` 把底部 `.open-slot`（`✱ ONE LEFT OPEN`）直接推入底部 17% 字幕区！
4. **Scan 3 + 硬失败（`03:06:47 – 03:07:35`，48s）**：
   - `Scan 3` 检出 **11 条残留 `canvas_overflow` + 26 条 F7 新增字幕 `content_overlap` = 37 条阻塞错误**。
   - `verify_overlap_autofix.py` 因 `span.open-mark / span.open-label` 无 `caption-strip` 祖先而放弃自动修复；`evaluate_soft_fail` 因 `37 > 3` 拒绝降级放行，任务彻底失败。

---

### 2. 七大系统级根因代码级定位

#### 根因 1：`isBlockingCanvasOverflow` 误杀 100% 离屏镜头平移舞台，且 `fixHint` 与防静音守卫形成逻辑死锁
- **代码位置**：
  - `scripts/lib/verify-check-parse.mjs` L576–630（`isBlockingCanvasOverflow`、`splitCanvasOverflow`）
  - `scripts/verify-report.mjs` L318–320
  - `html_utility/verify.py` L487–494, L711, L744–777
- **机理剖析**：
  1. F3（`spatial-pan-stations`，`220cqw` 横移世界）与 F4（`camera-journey`，地图镜头推拉）在镜头停靠某一站点时，其余站点必然处于 `[-800px, -213px]` 或 `[2074px, 3013px]` 的**完全离屏位置**（被 `#root { overflow: hidden }` 正常裁剪，屏幕内无任何半截断文字）。`isBlockingCanvasOverflow()` 未区分**“横跨画布边界的文本裁切”**（如 `left=1700, right=2032`）与**“100% 位于视口外的离屏平移元素”**（`right <= 0` 或 `left >= 1920`），将其全部提升为阻塞 `error`。
  2. `splitCanvasOverflow` L621 写了 `fixHint: info.fixHint || "Remove white-space: nowrap..."`——由于 CLI 原生 `info.fixHint` 非空，短路保留了 **`"…or mark intentional off-canvas animation with data-layout-allow-overflow."`**；同时 `verify-report.mjs:318` 仅对 `["content_overlap", "text_occluded"]` 屏蔽了原生 `fixHint`，**漏掉了 `"canvas_overflow"`**。
  3. `verify.py:711` 的 `_ALLOW_ATTR_RE` 却包含了 `overflow`，且 L767 `if delta >= 2 or (delta == 1 and not style_script_changed)` 只要新增 `>=2` 个属性，**哪怕同时改了 CSS/GSAP 也会无条件整文件回滚**（与 L489 回滚提示语自相矛盾）。这直接构成了“门禁提示教模型加属性 → 守卫见属性必回滚”的死循环。

#### 根因 2：汇总统计行带 `✗` 前缀催生幽灵 Worker `__other__`，引发并发文件覆写竞态
- **代码位置**：
  - `scripts/verify-report.mjs` L274, L287
  - `html_utility/verify.py` L456–457, L571–592, L1005–1023
- **机理剖析**：
  - `verify-report.mjs:274` 输出 `  ✗ promoted 14 real canvas_overflow finding(s) from info to error`。
  - `verify.py:572` 的 `_split_scan_by_file()` 按 `^\s*✗` 匹配错误行，因该行不含 `compositions/frames/*.html`，将其归入 `current = "__other__"`；而 `_filter_summary_for_file(tail, "__other__")`（L456）**直接原样返回未过滤的全量 `tail`**（内含所有帧的文件名与修复指令）！
  - `ThreadPoolExecutor(max_workers=4)` 随即让 `__other__` 与 `09`、`01`、`03` 等单文件 worker **同时并发读写同一批 HTML 文件**，不仅在两轮中白烧 **320.2 秒墙钟、30 turns、85.6k input + 50.1k output（45.1k thinking）**，还直接导致文件编辑冲突与 F3 有效修复被连坐回滚。

#### 根因 3：`parseCheckJson` 盲信选择器首次出现归因（`f.sourceFile`），跨帧冤枉 `01-worth-remembering.html`
- **代码位置**：`scripts/lib/verify-check-parse.mjs` L64–85, L505–517
- **机理剖析**：
  - `hyperframes check` 对同名通用选择器（如 `span.spike`）按去重后首个携带该类名的帧文件归因（代码 L491 注释早已记录过 `6b0795df` 同类跨帧归因缺陷）。
  - 本次 `t=192.8–204.9s`（属于 F9 `185.78s–205.19s`）与 `t=134.6s`（属于 F7 `131.80s–164.31s`）的 `span.spike` 发现项，均被填成了 `f.sourceFile = "compositions/frames/01-worth-remembering.html"`（播放区间 `0–12.03s`），导致 F1 在 Round 2 和 Round 3 连续两次被冤枉修改和回滚。

#### 根因 4：`verify-report.mjs:326` 的 `chk.errors.slice(0, 20)` 截断导致跨文件错误漏派
- **代码位置**：`scripts/verify-report.mjs` L324–326
- **机理剖析**：
  - 当单帧字幕词级碰撞较多时（如 F9 一个元素与 9 个 `#caption-word-*` 碰撞就占掉 9 行，F3 10 个元素离屏占掉 10 行），`chk.errors.slice(0, 20)` 直接把排在第 21 位之后的其它帧错误（Scan 1 中的 F4、F7）全部截掉。
  - `verify.py` 依赖文本区 `── error findings ──` 拆分文件派单，导致被截断帧在 Round 2 根本未获派单，直到 Round 3 才首次暴露，丧失了二次纠错机会。

#### 根因 5：`known-failures.mjs` `where()` 折叠截断导致单文件过滤误删整条修复规则 + 缺少字幕保护区红线
- **代码位置**：`scripts/known-failures.mjs`、`html_utility/verify.py` L452–484
- **机理剖析**：
  - `known-failures.mjs` 渲染 `canvas_overflow` 摘要时仅拼接前 4 条发现所在文件名，其余折叠为 `…+10`。当 F3 独占前 10 条时，摘要行内**只出现 `03-1893.html`**。
  - `_filter_summary_for_file(tail, "compositions/frames/07-breadth-of-study.html")` 检查该编号规则行不含 `07-breadth-of-study.html`，直接把整条 `2) canvas_overflow` 修复指南删光！
  - 结果 F7 worker 既没拿到 `canvas_overflow` 修复准则，也没看到 `17%` 字幕禁区约束（该约束仅在 `content_overlap` 规则下才打印），为了消除顶部 `y=-62` 溢出直接把 `.stage { padding-bottom: 17cqh }` 砍成 `4cqh`，酿成 26 条字幕碰撞灾难。

#### 根因 6：`05#1-hedge` 漏写全屏层初始隐藏逃过 `frame-selfcheck.mjs`，触发机械门禁短路浪费 Round 1
- **代码位置**：`scripts/frame-selfcheck.mjs`、`scripts/verify-all.mjs` L17–20、`html_utility/verify.py` L1365
- **机理剖析**：`frame-selfcheck.mjs` 未覆盖 `@hyperframes/lint` 的 `gsap_fullscreen_overlay_starts_visible` 规则，且 `verify.py` 将仅需 1 行确定性补 `opacity: 0` 的静态 lint 修复与昂贵的布局修复共用同一个 `max_fix=3` 循环计数器。

#### 根因 7：长视频下 `verify-report.mjs` 全量重扫开销失控（单次 `46–48s`）
- **代码位置**：`scripts/verify-report.mjs` L81–83, L117
- **机理剖析**：每轮复扫串行 `spawnSync` 12 次 `frame-selfcheck.mjs`，并对整部 `269.2s` 合成页执行全时长 Chromium `hyperframes check . --json`（`--dirty-frames` 仅作用于 `visual` 阶段截图，未作用于 `check`），3 次复扫仅机械扫描就耗掉 `142s`。

---

## 四、成片效果、耗时与成本全维度评估

### 1. 视频生成效果评估（基于 12 帧 HTML 与 `contact-sheet-{1,2}.jpg` 实测）

1. **排版与视觉缺陷清单**：
   - **F7（`frame-06`，`07-breadth-of-study.html`）**：顶部 `* DISCIPLINES` 紧贴画布上沿，`Almost` 与 `everything.` 两行间距过大撑爆高度；底部虚线槽 `* ONE LEFT OPEN`（Round 3 误改 `padding-bottom: 4cqh` 后）与字幕框 `"social sciences,"` 严重重叠。
   - **F10（`frame-09`，`10-research-that-leaves-campus.html`，`10#1-hedge` 产物）**：斜体金句 *"The lab can be a mountain, a river, a ship"*（`top: 52cqh, z-index: 3`）上沿直接插进中心黑圆 `.rtlc-hub`（底边 `51cqh, z-index: 5`）内部，形成肉眼刺眼的黑底压黑字，且因采样中心点在 `52cqh > 51cqh` 逃过了 `hyperframes check`。
   - **F9（`frame-08`，`09-the-four-words.html`）**：Round 2 将 `.motto-stage` 暴力上移至 `top: 6cqh` 后，标题行与底部三枚胶囊（`Late-night labs` 等）之间形成约 `45%` 画布高度的巨大空白断裂带。
   - **F5（`frame-04`，`05-luojia-hill-by-east-lake.html`，`05#1-hedge` 产物）**：因 80s 触发降级对冲简版，仅用三个粗糙的橙色梯形 + 灰白网格矩形 + 纯黑底部色块代表“珞珈山与东湖畔的武大建筑群”，长达 **33.2 秒**的画面审美质感明显偏弱。
   - **F8（`frame-07`）& F11（`frame-10`）**：F8 主标题 `"Fields at the top,"` 末尾残留逗号且中点时刻右侧 1/3 留空；F11 珊瑚色胶囊 `#CC785C` 上印深墨色 `#141413` 小字对比度偏紧，下半屏留白偏空。
2. **叙事节奏与风格/语种路由问题**：
   - **单帧时长过长（均值 `22.4s/帧`，4 个帧达 `28.8–33.2s`）**：300s 视频仅切 12 帧，单帧承载 3–4 句长旁白，导致单帧静止等待时间过长、子场景堆叠过多（直接推高了 `frame_html` 思考耗时与垂直溢出率）。
   - **语种/时长/风格默认配置与中文一句话意图脱节**：用户输入 `"给我生成一个视频，介绍武汉大学"` 未指定任何参数，上游默认下发 `300s + English + code-editorial`（禁止实景图的代码社论风），既拉长了 4 倍生成耗时，又限制了山水校园/樱花题材的视觉表现力。

### 2. 耗时与成本优化空间总结

- **耗时空间**：`910.0s` 中有 **`478.0s`（Verify 死锁与幽灵会话）+ `~73s`（`visual F8` 单帧思考尖峰）+ `~50s`（TTS 低并发阻塞）+ `~45s`（`frame_html` 长帧思考与过早对冲）** 属于纯粹可消除损耗。即使是 269s/12 帧长视频，修复后含 GPU 渲染也可稳定压至 **`260–330s`**（若默认时长按意图合理路由至 `60–90s`，端到端可压至 **`180–220s`**，提速 **65%–75%**）。
- **成本空间**：修复 Verify 死锁与 `__other__` 幽灵会话可直接砍掉 **`186k` uncached input + `96k` output**；校准 `HEDGE_AFTER` 与按复杂度分档 `effort` 可再省掉 **`~50k` 被 kill 幽灵输出 + `~45k` 冗余 thinking**；微调预热秒数补齐 F2 缓存命中可再省 **`~13k` uncached input**——综合单任务 Token 成本可下降 **60%–70%**。

---

## 五、分级落地修改方案（代码级可执行清单）

### P0 级：彻底根治 Verify 失败死锁与幽灵并发（必改，立即解除线上故障）

#### P0-1：消灭 `__other__` 幽灵并发 Worker（`verify-report.mjs` + `verify.py`）
1. **`scripts/verify-report.mjs`（L274, L287）**：将提升汇总日志前缀从 `  ✗ promoted ...` 改为信息标识 `  ℹ promoted ...`（不再伪装成单条错误发现行）。
2. **`html_utility/verify.py`（`_split_scan_by_file`，L571–592）**：
   - 当某条 `✗` 行未匹配到 `_FRAME_FILE_RE`（即无法归属具体帧文件）时，跳过或仅记入日志诊断，**绝不生成携带未过滤全量 summary 的 `__other__` 并发线程**；
   - 若确实存在全部行均无文件名的全局错误，`order` 仅含 `"__other__"` 时已自然回退单 worker 串行执行，严禁与单文件 worker 混跑。

#### P0-2：修复 `canvas_overflow` 离屏镜头平移误杀 + 消除 `fixHint` 与防静音守卫死锁
1. **`scripts/lib/verify-check-parse.mjs`（`isBlockingCanvasOverflow` & `splitCanvasOverflow`，L576–630）**：
   - **豁免 100% 完全离屏的水平平移站点**：当 `typeof right === "number" && right <= 0` 或 `typeof left === "number" && left >= width`（元素整体在画布左右视口之外，而非横跨 `x=0` 或 `x=width` 边缘被截断）时，返回 `false` 保留为 `info` 不提升为 `error`！（真正撑破画布边缘的文字必然满足 `left < 0 && right > 0` 或 `left < width && right > width`，或发生垂直溢出 `top < 0` / `bottom > height`）。
   - **强制覆盖 `fixHint`（修复 `||` 短路漏洞）**：将 L621 `fixHint: info.fixHint || "..."` 改为**无条件覆写**：
     ```js
     fixHint:
       "Constrain container max-width (<= 84cqw), allow wrapping (remove white-space: nowrap), or tighten font-size/gap/line-height so text stays inside the top 83% stage (NEVER reduce padding-bottom into the bottom 17% caption band, and NEVER add data-layout-allow-overflow).",
     ```
2. **`scripts/verify-report.mjs`（L318）**：将 `"canvas_overflow"` 与 `"escaped_container"` 一并从原生 CLI `fixHint` 透传中排除，或统一只展示上述安全覆写后的 `fixHint`。
3. **`html_utility/verify.py`（L452–494）**：
   - **修复 `_filter_summary_for_file` 因 `…+N` 折叠误删规则**：当 `known-failures.mjs` 某条规则（如 `canvas_overflow`）包含 `…+\d+` 折叠标记且当前单文件 `fragment` 的错误行中确实含有该 `code` 时，**保留该编号规则的修复指导正文**；
   - **修正 `_ANTI_SILENCING_REJECTED_NOTE`（L487）**：明确写明 `data-layout-allow-overlap` / `data-layout-allow-occlusion` / `data-layout-allow-overflow` 均受管控，且新增 `>=2` 处属性**无论是否同时修改 `<style>`/`<script>` 均会被自动回滚**。

#### P0-3：按时间戳校正跨帧选择器误归因（`verify-check-parse.mjs`）
- **涉及文件**：`scripts/lib/verify-check-parse.mjs`（L45–85, L505–517）、`scripts/verify-report.mjs`（L213–217）
- **具体改动**：
  - 新增 `frameTimeRanges(indexHtml)` 解析每帧 `[start, start + duration]`；
  - 在 `parseCheckJson` 中，当 `f.time`（或 `[f.firstSeen, f.lastSeen]` 中点）存在且**不在 `f.sourceFile` 对应帧的 `[start - 0.1, end + 0.6]` 区间内**时，自动按时间戳重映射到当时唯一处于活跃播放窗口的帧文件（若处于双帧转场重叠窗则优先匹配 DOM 实际含该选择器的帧），彻底终结 F9/F7 `span.spike` 甩锅 F1 的问题。

#### P0-4：解除 `verify-report.mjs` 前 20 条错误截断对派单的遮蔽
- **涉及文件**：`scripts/verify-report.mjs`（L324–326）
- **具体改动**：
  - 对 `chk.errors` 按 `(file, code, selector)` 聚合折叠同元素多字幕词重复报错（如 `#nine-w3 overlaps #caption-word-*` 9 条合并为 1 条代表项并标注 `×9`），并将打印上限从 `slice(0, 20)` 提升至 `slice(0, 60)`（或保证**每个有错的 `file` 至少完整打印前 5 条错误**），确保 `_split_scan_by_file` 首轮就能覆盖全部出错帧，绝不把 F4/F7 漏到最后一轮。

#### P0-5：前置拦截/自动修复 `gsap_fullscreen_overlay_starts_visible` + 严守 17% 字幕禁区
1. **`scripts/frame-selfcheck.mjs` & `html_utility/frame_html.py`**：在 `_normalize_frame_html` / `frame-selfcheck.mjs` 中增加全屏遮罩层初始可见性检查（或对 `t=0` 起做淡入但未设初始 `opacity: 0` 的全屏层自动补齐 CSS/JS 初始隐藏），避免进入 `verify` 浪费一整轮 `max_fix` 额度。
2. **`html_utility/verify.py`（`_fix_prompt_prefix`）**：在所有 Verify 修复会话通用硬约束中永久加入一条：
   > *"- Caption keep-out invariant: the bottom 17% of the 1920x1080 canvas (`y > 896px` / `> 83cqh`) is reserved for root captions — NEVER shrink stage `padding-bottom` below `17cqh` or push elements downward to fix top overflow; tighten font-size, line-height, or flex gap instead."*

#### P0-6：升级 3 轮耗尽后的兜底决策机制——「硬故障必失败 + 软瑕疵降级放行（打告警）+ 按帧回退历史最优快照」
- **设计原则**：走到 Verify 第 3 轮结束时已耗时 10–15 分钟并消耗全量前置成本，而放行进入渲染交付又会触发 `htmlvideo_task.py:377` 的 `resolve_video_settle_credits` 正式扣费结算；因此既不能“一刀切硬失败”（把 95% 画面完好的成片因局部排版瑕疵直接作废），也不能“无条件全放行”（把白屏/黑屏/动画卡死废片交付并扣费）。
- **涉及文件**：`html_utility/verify.py`（`evaluate_soft_fail`、`_try_degraded_pass`、`_apply_model_fix`，L66–77, L993–1054, L1166–1314）
- **具体升级项**：
  1. **按帧保留历史最优轮次快照（Best-Round Rollback，防“越修越坏”）**：
     - 复用每轮修复前的 `_snapshot_composition_html` 快照，在每轮复扫后按单帧对比错误评分（`caption_keepout` 权重最高，其次为其他 `check` 错误数）；
     - 若某帧在本轮修改后错误数反而上升或新引入了字幕带重叠（例如本次 Round 3 的 `07-breadth-of-study.html` 从 2 条顶部轻微溢出恶化为 26 条字幕重叠），**立即将该帧单文件回退至上一轮更干净的快照版本**。
  2. **严格分级「硬阻断」与「软瑕疵降级放行」**：
     - **硬阻断（直接失败退出，不渲染、不扣费）**：JS `runtime_error` / 组装或转场损坏、导致白屏遮挡的 `lint_errors`、以及 **`VISUAL_GATE: FAIL`（`verify-pixels.py` 检出主舞台空白 `empty` 或坍塌 `collapse`）**；
     - **软瑕疵（跑过 `--phase visual` 像素门禁确认画面非空后降级放行）**：仅剩布局/对比度类发现（`canvas_overflow`、`escaped_container`、`contrast_aa_failure`、`text_box_overflow`、`content_overlap`、`text_occluded`）。
  3. **修正 `evaluate_soft_fail` 的“虚胖计数”与长视频死阈值**：
     - **按 `(file, non_caption_selector, code)` 去重计数**（避免 F7 单个 `.open-label` 元素在 6 秒内碰到 26 个逐词 `#caption-word-*` 被放大 26 倍直接击穿 `max_errors=3`）；
     - 将 `caption_keepout` 从“1 词即一票否决”调整为“仅当受影响帧数 `> 2` 时否决”，单帧局部边缘碰字幕在像素门禁通过后允许降级交付；
     - 放行上限随视频总帧数动态缩放：`max_unique_defects = max(3, ceil(total_frames * 0.25))`、`max_affected_frames = max(2, ceil(total_frames * 0.25))`。
  4. **可观测性闭环**：降级放行时业务侧正常交付成片，同时落盘 `snapshots/verify-degraded.json` 并在日志打出独立高优监控告警（`WARNING` / 非阻断 `ERROR` 指标 `VERIFY_DEGRADED_PASS`），供日常巡检追踪“一次通过率 vs 降级放行率”，确保底层回归问题不被静默掩盖。

---

### P1 级：耗时、成本与稳定性深度优化

1. **校准长视频 `HEDGE_AFTER` 与复杂度分档 `effort`（`html_utility/frame_html.py`、`visual.py`）**：
   - 将 `DEFAULT_HEDGE_AFTER` 从 `80s` 调整为**按帧时长自适应**：`duration <= 12s` 用 `80s`，`duration > 12s` 用 **`100s`**（消除 `87–92s` 正常完成帧上的 4 次无效双跑浪费）；
   - 对 `Reproduce` 模式且单帧 `duration <= 15s` 的简单蓝图帧（如 `titlecard-reveal`、`kinetic-type-beats`），首轮直接以 `effort="low"` 派发（实测 `12–15s` 出稿且 `selfcheck` 一次通过）；
   - 在 `visual.py` Phase B 提示词中明确限制思考篇幅（禁止在 thinking 中逐句预演完整散文草稿），消除 `visual F8` `106s / 15.9k thinking` 长尾；
   - **重试不跨档击穿缓存**：`frame_html` 自检小修重试保持相同前缀缓存命中，或权衡 `low` 档极速返回（`13.8s`）与 `7.4k` cache miss 的净收益（当前 `low` 档省下的 `~10k` thinking 输出价值远高于 `7.4k` 输入缓存差价，维持重试 `effort="low"` 是划算的）。
2. **微调预热窗口彻底拿下 F2 缓存命中（`visual.py` & `frame_html.py`）**：
   - `HTMLVIDEO_VISUAL_WARMUP_SECONDS`：`3.0s → 3.8s`；
   - `HTMLVIDEO_FRAME_HTML_WARMUP_SECONDS`：`4.8s → 5.8s`（补足 `11.5k` 大 Prompt Prefill + KV 落盘所需的最后 `0.6s`，使首轮命中率从 `10/12` 升至 `11/12`）。
3. **长视频 `verify-report.mjs` 扫描提速**：
   - 将 `verify-report.mjs:81` 串行 12 次 `spawnSync("node", ["frame-selfcheck.mjs", ...])` 改为**同进程直接 `import` 函数校验**（消除 12 次 Node 子进程冷启动）；
   - Round 2+ 复扫时对未修改的帧跳过 `frame-selfcheck`，并评估为 `hyperframes check` 增加按脏帧时间区间 `[minStart - 1s, maxEnd + 1s]` 局部采样参数（可将 269s 长视频复扫从 `47s` 压至 `~10s`）。
4. **立即恢复容器 GPU/NVML 与提升 TTS 并发（运维 + 环境变量）**：
   - 重启/修复 worker 容器 NVML 句柄（消除 `03:24` 日志中的 `Failed to initialize NVML: Unknown Error` CPU 软渲染退化）；
   - 确认线上 `HYPERFRAMES_TTS_CONCURRENCY=5` 已生效，将 12 段长配音耗时从 `104s` 压至 `~30–35s`。

---

### P2 级：成片视觉品质与产品路由升级

1. **堵住 `constellation-hub` 等中心圆环与副标叠字盲区**：
   - 在 `skills/hyperframes-animation/blueprints/constellation-hub.md`（同步 `.claude/skills/`）中明确：中心 Hub 圆（`top: 40cqh, height: 22cqh`）底部延伸至 `51cqh`（外环至 `57cqh`），任何底部总结副标 `subhead` 必须放置在 **`top >= 74cqh`（且 `<= 80cqh` 高于字幕线）或顶部 `<= 14cqh`**，严禁放在 `48–60cqh` 腰部穿过圆环下沿；
   - 在 `frame-selfcheck.mjs` 或 `verify-pixels` 中对 `z-index` 较低的文本块增加**四边中点（含顶边 `top+2px`）**遮挡检测，弥补单中心点 `elementFromPoint` 漏检上半截压字的盲区。
2. **`video_intent` 增加智能默认参数推荐 + 控制单帧时长上限**：
   - 在 `intent.py` 输出 JSON 中新增可选推荐字段 `suggested_language`（中文输入且面向中文受众默认 `"zh"`）、`suggested_duration`（一句话泛科普默认 `60` 或 `90`，而非 `300`）、`suggested_style`（高校/人文/文旅推荐温暖叙事预设而非 `code-editorial`），供上游在用户未显式指定时采纳；
   - 在 `storyboard` 契约中限制单帧旁白词数与时长上限（**单帧建议 `8–15s`，硬上限 `<= 20s`**；若总时长 `300s` 则相应拆分为 `20–24` 帧），避免 `33s` 超长单帧导致画面呆滞与排版拥挤。

---

## 六、预期量化收益汇总

| 指标维度 | 本次 `6b249fe8` 实测（300s/12帧） | 落地 P0 + P1 后同规模（300s/12帧）预期 | 配合 P2 智能默认时长（90s/10帧）预期 |
|---|---:|---:|---:|
| **Verify 通过率与耗时** | **失败（37 errors） / `478.0s`** | **一次或 1 轮内 PASS / `35–85s` (-85%)** | **首扫 PASS / `20–30s`** |
| **端到端总耗时（含渲染）** | `910.0s` *(未进渲染即失败)* | **`270–330s (~5.0m)`** *(GPU 渲染)* | **`185–225s (~3.4m)`** |
| **LLM Output Tokens（含被 kill）** | **~358k** *(Thinking ~289k, 80.8%)* | **~145k–175k (-53%)** | **~95k–115k (-70%)** |
| **LLM Uncached Input Tokens** | **~328k** *(Verify 占 186.6k)* | **~95k–115k (-66%)** | **~75k–90k (-74%)** |
| **成片视觉质量** | F5 简陋梯形、F7 字幕叠字、F9 腰部断层、F10 黑圆压字 | 0 字幕重叠、0 错帧误改、0 离屏死锁、对冲误触发率 <10% | 语种/风格贴合中文题材、单帧节奏紧凑（8–12s）、0 遮挡叠字 |
