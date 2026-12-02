# `6b0d15171cd4c5b0` 全流程复盘、结论审计与下一轮完整可执行优化方案（2026-12-01）

> **关联任务**：`6b0d15171cd4c5b0`（意图任务 `6b08f93e617a8674`；运行时间 `2026-11-30 06:18:00–06:24:36 UTC` / 北京时间 `14:18:00–14:24:36`；**9 帧 / `60.6s` 成片 `12.21 MiB` (`12.81 MB`) / 总耗时 `396.7s` (`6.61m`) / `verify` 首扫直过 0 LLM 修复**；项目目录 `/app/videos/2026-11-30/userclm17956083283637832/6b0d15171cd4c5b0`）  
> **对照基线**：`6b0ad9c1efa9e750`（11-28 13:40 UTC，同模型 `deepseek-v4.1-flash`，9 帧 / `63.9s` 成片 `8.23 MiB` / 总耗时 `409.1s`，详见 `docs/2026-11-28-6b0ad9c1-pipeline-review-and-optimization-plan.md`）、`6b0a4a1a520a7d3d`（11-28 03:27 UTC，`deepseek-v4-pro-0813`，9 帧 / `778.0s`）  
> **核验依据**：`log/htmlvideo_worker.log.2026-11-30.log`（L9–L627）、21 份 Claude Code 会话 JSONL（20 份完成 + 1 份取消对冲）、21 份 `/app/log/api-bodies/*.request.json` 与 20 份 `.response.json`、`assets/voice/01..09.{mp3,json}` 纳秒级落盘时间戳、`ffprobe` 音视频流实测、`verify` 子步骤独立计时基准、全量 9 份帧 HTML、10 张高清单帧 PNG 快照与 `contact-sheet-1/2.jpg`，以及 `create_pipeline.py` / `visual.py` / `frame_html.py` / `render.py` / `quic_http_transport.py` / `frame-selfcheck.mjs` / `verify-all.mjs` / `verify-report.mjs` / `frame-midpoints.mjs` / `snapshot.ts` / `captureCompositionFrame.ts` 源码交叉审计。

---

## 1. 初版复盘结论审计（3 项精确纠偏 + 6 项关键遗漏补充）

经源码、API 原始载荷、`ffprobe` 流信息、全量高清快照及子步骤实测重放交叉复核，初版分析**核心主结论（P0-1 TTS 并发 `-42.1s`、P2-1 `visual` 思考量 `-70.5%`、P0-2/P1-1 `verify` 首扫直过 0 LLM 调用、运行当时 GPU 不可用导致 `render` 软渲染回退 `+46.6s`、F4/F5 在 thinking 内预写代码导致 `frame_html` 长尾 `+47.5s`、F7 存在 2.6s 空卡死窗）完全准确**，但存在 **3 项归因/细节偏差**与 **6 项新挖出的关键遗漏**，本方案已全部修正并纳入执行闭环：

| 审计维度 | 初版结论判定 | 复核结论与精确纠偏 / 补充说明 |
|---|---|---|
| **1. `verify` (`54.8s`) 内部耗时归因与 P2-2 优化方向** | **❌ 耗时拆解有误（重大纠偏）** | 初版误以为 `snapshot` 单页串行截 10 张图耗时 `~51s` 且受无 GPU 拖累，建议改 `@hyperframes/cli` 多页并行截图以压至 `20–25s`。<br>**实测子步骤拆解**：`prepare` = **`4.0s`**；机械门禁 `verify-report.mjs` = **`~30.0s`**（含独立 `hyperframes lint` **`3.86s`** + **`hyperframes check --json` `24.51s`** + `selfcheck/transitions` `~1.5s`）；视觉门禁 `visualGate` = **`~18.5s`**（**`hyperframes snapshot` 实测仅 `17.38s`** + `verify-pixels.py` `~1.0s`）。<br>**源码核实**（`snapshot.ts` L626、`captureCompositionFrame.ts` L66–L141）：① 未设 `GEMINI_API_KEY` 时 `--describe` 默认静默跳过，`--describe false` 省 `0s`，`--no-end` 少截 1 帧仅省 `~1.5s`；② `snapshot` 固定默认软件光栅，与宿主机有无硬件 GPU 无关，且 `17.4s` 中约 `~11s` 为一次性冷启动（字体内联打包 + 启动 Chrome + WebGL 预编译 4 个 `push-slide` 转场 + `1.5s` 静置），10 次 seek 截图本身仅 `~6s`。<br>**正确优化路径**：① 消除 `verify-report.mjs` 与 `hyperframes check` 之间的**双重 `lint`**（立省 **`3.9s`**）；② 在 `verify-all.mjs` 首轮将 `mechanicalGate`（`~26s`）与 `visualGate`（`~17s`）**并行执行**，无需侵入 CLI 源码即可将 `verify` 从 `54.8s` 直接压至 **`~30–32s`（净省 `~22–24s`）**。 |
| **2. `visual` 省时口径与全链路关键路径墙钟闭合账本** | **⚠️ 需区分阶段累计与关键路径墙钟** | `create_pipeline.py` L186 记录的 `visual: 41.6s` 为 `Phase A (20.8s) + Phase B (20.8s)`。由于 Phase A 全程与 `audio (61.8s)` 并行，Phase A 从 `35.5s → 20.8s` 的 `-14.7s` 仅贡献 Token 节省，不减少端到端墙钟。<br>**分秒闭合的关键路径墙钟账本**：`init 3.6s (0.0s)` + `storyboard 20.3s (-14.0s)` + `[max(audio, Phase A) 61.8s + Phase B 20.9s = 82.7s] (-67.3s)` + `packets 0.4s (+0.1s)` + `frame_html 140.9s (+47.5s)` + `verify 54.8s (-19.8s)` + `render 93.6s (+46.6s)` + `调度 0.4s (-5.5s)` = **`396.7s`**。 |
| **3. F9 (`58.016s`) 按钮提前裸露再闪断重弹缺陷** | **❌ 初版误判为正常时序** | `index.html` 中 F9 `data-start="55.462"`，故快照 `58.016s` 对应帧内 **`2.554s`（早于 `2.6s` 入场时间）**。此时 `.f9-body` 副标题正常隐藏，但 `09-try-it-tonight.html` L279 对 `.f9-cta-pill` 写了 `tl.fromTo(..., { autoAlpha: 0, scale: 0.82 }, { ..., immediateRender: false }, 2.6)` 且漏写 `tl.set(".f9-cta-pill", { autoAlpha: 0 }, 0)`，导致按钮在 `1.9s–2.6s` 随父卡片**提前裸露 `0.7s`**，到 `2.6s` 突然闪灭归零再重弹一次（对应 `lint` 的 `gsap_timeline_set_initial_hide` 告警）。 |
| **4. P1-1 `shared_stage_script_mutation` 门禁在 F3/F6 被静默绕过 + 旧提示词残留** | **🆕 补充高优门禁漏洞** | ① `frame-selfcheck.mjs` L799 仅当文件含 `data-skeleton="stage"` 时才扫描脚本；但在 `text_out=True` 模式下，模型在 F3 与 F6 重写 `.hf-stage-lockup` 时剥掉了 `data-skeleton="stage"` 属性，导致该门禁在这两帧完全短路失效！<br>② `frame_html.py` L926–L928 仍残留旧句 *"checking off a slot only toggles their display/color or calls `__hf.draw` on the existing `.hf-stage-check path`"*，且 `visual_design` 仍产出了 *"slot one active then done on F3"*，与顶栏只读规则冲突。 |
| **5. F5 珊瑚红字（`#E85D4E`）违背契约的提示词根因** | **🆕 补充根因定位** | `visual.py` L517/L1046 与 `frame_html.py` L1027 的禁色枚举写了 `(never yellow/lime/mint/peach text on white)`，只列了浅糖果色而**漏列了 `coral` / `sky` / `violet` / `lavender`**，导致 F5 模型在 thinking L204 自检时误判白底写 `#E85D4E` 字合法。 |
| **6. `visual` Phase B 与 `frame_html` 存在无效/过长的 `5.0s` 前缀预热空等** | **🆕 补充无损提速点（白捡 `~8.5s`）** | API 请求时间戳（`1796019566.32` F1 → `1796019571.42` F2–F9）证实：`visual` Phase B 硬等了 `5.0s` 预热，但 F2–F9 与 F1 一样仅命中 `cache_read=768`（共享用户前缀命中 `0`），**`5.0s`（占 Phase B 墙钟 24%）纯属空等**；`frame_html` `9.6k` 输入在 `deepseek-v4.1-flash` 上 prefill `<1.0s` 即建好 `6,912` 缓存，将 Phase B 预热置 `0s`、`frame_html` 预热收紧至 `1.5s` 可无损立省 **`8.5s`**。 |
| **7. QUIC 超时降级 `rsync` 的完整链路** | **🆕 补充基础设施归因** | `ffprobe` 证实两轮编码均为 `libx264`，本轮因 4 个 `push-slide` 转场 + 径向光晕使码率由 `1080 kbps`（`8.23 MiB`）升至 `1691 kbps`（`12.21 MiB`，`+48.4%`）。`quic_http_transport.py` L144 证实 `quic_err=timeout` 系 QUIC sidecar（`192.168.3.7:8470`）在 **`~5.5s` 返回 HTTP 504（且 `retryable=False`）**——按 `~2.7 MB/s` 吞吐，文件超 `~11–12 MiB` 必然触发 sidecar 5s 流超时。 |
| **8. `frame-midpoints.mjs` 冗余第 10 帧与 F3 贴边微瑕、卡片字节余量** | **🆕 补充工程细节** | ① `frame-midpoints.mjs` 未排除 `captions` 全片层（`0–60.57s`），多算出一个 `30.285s` 中点（与 F5 中点 `30.524s` 仅隔 `0.24s`），白截第 10 张图并多拼一张 `contact-sheet-2.jpg`。<br>② F3 `.f3-fair` 胶囊 `padding: 0 0.6cqw` 上下内边距为 `0`，致 `Bodoni Moda` 字母 `f` 顶缘轻微贴框。<br>③ `frame-worker-card.md` 已达 **`7,985 B / 8,000 B`（仅余 `15 B`）**，新增门禁与规则须全部落入脚本与 Python 侧，严禁撑破卡片上限。 |

---

## 2. 上轮改造验收与 `6b0d1517` 全链路深度复盘

### 2.1 阶段耗时、关键路径墙钟与成本对照总表

| 阶段 / 指标 | 上轮前 `6b0a4a1a` (v4-pro) | 上轮 `6b0ad9c1` (v4.1-flash) | **本次 `6b0d1517` (v4.1-flash)** | 较上轮变化 | 验收判定 |
|---|---:|---:|---:|---:|---|
| **`init`** | `3.6s` | `3.6s` | **`3.6s`** | `0.0s` | ✅ 稳定 |
| **`storyboard`** | `52.6s` (`1,366` thk) | `34.3s` (`3,641` thk) | **`20.3s`** (`1,013` thk) | **-40.8% (`-14.0s`)** | ✅ 显著加速 |
| **`audio` (TTS, 并发=2, 与 Phase A 并行)** | `101.4s` (并发=1) | `103.9s` (并发=1) | **`61.8s`** (并发=2, 0 重试) | **-40.5% (`-42.1s`)** | ✅ **P0-1 完美达标**（空等 `69.0s → 41.0s`） |
| **`visual_design` (Phase A, 被 `audio` 掩盖)** | `184.9s` (`10.8k` thk) | `35.5s` (`5,018` thk) | **`20.8s`** (`2,063` thk) | **-41.4% / thk -58.9%** | ✅ 省 Token（墙钟被 `audio` 掩盖） |
| **`visual` Phase B (9 帧并行, 含 `5s` 预热)** | `70.7s` | `46.1s` (`9.1–45.3s`) | **`20.8s`**（`5s` 预热 + 单帧 `7.0–15.8s`） | **-54.9% (`-25.3s`)** | ✅ **P2-1 大超预期**（Phase B thk `-70.5%`） |
| **`packets` + `captions`** | `0.2s` | `0.3s` | **`0.4s`** (`0.2s + 0.2s`) | `+0.1s` | ✅ 稳定 |
| **`frame_html` (9 帧并行, 含 `5s` 预热)** | `366.6s` (9 对冲) | `93.4s` (0 对冲) | **`140.9s`**（9/9 首过，F4 触发 1 对冲后取消） | **+50.9% (`+47.5s`)** | ❌ **被 F4 (`134.6s`) / F5 (`105.6s`) SVG 长尾拖慢** |
| **`verify`** | `51.0s` (首扫过) | `74.6s` (R1 误报+LLM 修) | **`54.8s`**（**首扫直过，0 LLM 调用**） | **-26.5% (`-19.8s`)** | ✅ **P0-2/P1-1 生效**（内部仍有 `~22s` 并行压缩空间） |
| **`render`** | `47.5s` (GPU) | `47.0s` (GPU, `1918` 帧) | **`93.6s`**（**无 GPU 软渲染**, `1818` 帧） | **+99.1% (`+46.6s`)** | ⚠️ **运行当时容器 GPU 不可用回退软渲染** |
| **端到端总耗时（实测 / 同 GPU 可比口径）** | `778.0s` | `409.1s` | **`396.7s` / 可比 `350.1s`** | `-3.0%` / **可比 `-14.4%`** | 🟡 改造本身净省 `~59s`，被软渲染与 F4 长尾抵消 |
| **全流程 Input / Cache Read** | — | `115,526` / `68,864` | **`101,914` / `62,976`** | **Input -11.8%** | ✅ `frame_html` F2–F9 稳定命中 `6,912` 缓存 |
| **全流程显性 Output / Thinking** | `118,070` / `72,624` | `153,046` / `104,828` (`68.5%`) | **`149,042` / `99,086` (`66.5%`)** | `-2.6%` / thk `-5.5%` | 🟡 前半程 Output `-56.9%`，被 `frame_html` `+17.2%` 抵消 |
| **被取消对冲隐性空烧** | `8` 进程 (`~102k`) | `0` 进程 (`0`) | **`1` 进程运行 `15s`（估 `~2–3k`）** | — | 🟡 仅 F4 超 `120s` 触发 1 次 `low` 对冲 |

### 2.2 21 个 Claude Code 会话逐笔交互账本

| 阶段 | 会话标签 | Session ID | 耗时 | Input | Cache Read | Output | Thinking | Thk% | 吞吐 (tok/s) | 思考草稿代码行 |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `storyboard` | `-` | `dcf4c291` | `19.7s` | `5,629` | `0` | `3,034` | `1,013` | `33.4%` | `154.3` | `0` |
| `visual_design` | `design` | `5f6eae7a` | `20.1s` | `4,797` | `0` | `2,813` | `2,063` | `73.3%` | `140.1` | `0` |
| `visual` | `F1` | `c55bad8a` | `7.0s` | `4,561` | `768` | `723` | `416` | `57.5%` | `103.8` | `0` |
| `visual` | `F2` | `0e99f315` | `12.4s` | `4,744` | `768` | `1,627` | `1,160` | `71.3%` | `131.2` | `0` |
| `visual` | `F3` | `3820e9c1` | `10.5s` | `4,244` | `768` | `1,194` | `726` | `60.8%` | `114.2` | `0` |
| `visual` | `F4` | `9666c96c` | `6.4s` | `4,586` | `768` | `749` | `325` | `43.4%` | `117.5` | `0` |
| `visual` | `F5` | `5d0b9a86` | `6.4s` | `4,634` | `768` | `668` | `226` | `33.8%` | `104.6` | `0` |
| `visual` | `F6` | `b28f7ad2` | `7.2s` | `4,690` | `768` | `880` | `503` | `57.2%` | `121.4` | `0` |
| `visual` | `F7` *(Phase B 最慢)* | `e9d04234` | `15.1s` | `4,257` | `768` | `2,155` | `1,695` | `78.7%` | `143.1` | `0` |
| `visual` | `F8` | `824b6aac` | `9.6s` | `4,425` | `768` | `1,180` | `821` | `69.6%` | `122.8` | `0` |
| `visual` | `F9` | `5de6b385` | `8.7s` | `4,314` | `768` | `1,063` | `667` | `62.7%` | `122.2` | `0` |
| `frame_html` | `01-the-guessing-problem#1` | `77269c82` | `74.6s` | `9,676` | `768` | `13,985` | `10,651` | `76.2%` | `187.6` | `50` |
| `frame_html` | `02-three-checks-one-order#1` | `7b348bba` | `66.1s` | `6,001` | `6,912` | `12,109` | `6,404` | `52.9%` | `183.2` | `26` |
| `frame_html` | `03-check-one-value#1` | `b16b2650` | `76.3s` | `5,593` | `6,912` | `14,723` | `9,549` | `64.9%` | `193.1` | `27` |
| `frame_html` | `04-check-two-quality#1` *(关键路径)* | `47e040a0` | **`134.6s`** | `5,587` | `6,912` | **`24,688`** | **`18,497`** | `74.9%` | `183.4` | **`50`** (`63.7k` chars) |
| `frame_html` | `04-check-two-quality#1-hedge` *(取消)* | `c03edf45` | `15.0s` *(rc=130)* | *(~5,587)* | *(~6,912)* | *(未落盘)* | — | — | — | — |
| `frame_html` | `05-check-three-timing#1` *(慢帧 2)* | `bd93f213` | **`105.6s`** | `5,743` | `6,912` | **`19,690`** | **`14,173`** | `72.0%` | `186.5` | **`62`** (`46.6k` chars) |
| `frame_html` | `06-when-all-three-align#1` | `704aba9c` | `56.5s` | `5,988` | `6,912` | `12,090` | `6,867` | `56.8%` | `213.9` | `49` |
| `frame_html` | `07-running-it-in-reverse-to-sell#1` | `507480de` | `56.6s` | `5,636` | `6,912` | `11,395` | `6,380` | `56.0%` | `201.2` | `23` |
| `frame_html` | `08-the-whole-checklist#1` | `77f37b1b` | `64.4s` | `3,441` | `6,912` | `12,060` | `9,154` | `75.9%` | `187.3` | `29` |
| `frame_html` | `09-try-it-tonight#1` | `29e27aac` | `63.3s` | `3,368` | `6,912` | `12,216` | `7,796` | `63.8%` | `193.0` | `18` |
| **总计** | **20 完成 + 1 取消（`verify` 0 调用）** | — | — | **`101,914`** | **`62,976`** | **`149,042`** | **`99,086`** | **`66.5%`** | — | **`334`** |

### 2.3 全片 9 帧视觉、时序与契约交叉审计汇总

| 帧 | 快照文件 | 视觉、动效与契约审计结论 |
|---|---|---|
| **F1** | `frame-00-at-3.037s.png` | **✅ 优秀（验证 P1-1 修复生效）**：`BUY OR SELL?` 主胶囊精确居中（`tl.set(".gp-hero", { xPercent: -50, yPercent: -50 }, 0)`），无 `aria-hidden` 误标，底部 `Stop guessing` 标签与漂浮背景胶囊层次干净。 |
| **F2** | `frame-01-at-9.492s.png` | **✅ 优秀（验证 P1-2 修复生效）**：共享舞台顶栏三槽 `dim` 整齐，主卡内 `01 VALUE / 02 QUALITY / 03 TIMING` 三张卡片图标、标题、副文案饱满，彻底消除上轮空白胶囊问题。 |
| **F3** | `frame-02-at-16.575s.png` | **🟡 整体良好，2 处细节问题**：左右对比卡清晰；但 ① 标题 `.f3-fair` 胶囊 `padding: 0 0.6cqw` 上下内边距为 `0` 致字母 `f` 轻微贴框；② 输出 HTML 剥掉了 `.hf-stage-lockup` 上的 `data-skeleton="stage"`，静默绕过了 `shared_stage_script_mutation` 门禁。 |
| **F4** | `frame-03-at-23.529s.png` | **✅ 视觉优秀（验证 P1-1/P1-2 顶栏保护生效）**：顶栏严格维持 `✓ 01 Value / ◦ 02 Quality / ◦ 03 Timing` 无脚本篡改；三枚仪表卡片（圆环、柱条、波形）视觉精致，唯一问题是 `gauge-track` 横移 + 多 SVG 推演消耗了 `18.5k` thinking tokens。 |
| **F5** | `frame-04-at-30.524s.png` | **🟡 违背禁糖果色正文契约**：折线图、`Spike top` 标签与顶栏状态准确；但左下角 `.ctt-steep`（`"Steep"`）使用了 `color: #E85D4E` 珊瑚红字落在白底卡片上，违背 `"no candy-colored text on cream/white"`。 |
| **F6** | `frame-05-at-37.664s.png` | **🟡 视觉良好，门禁属性脱落**：`Decision rule` 三行逐项打勾与 `5.15s` 后 `WAIT → BUY` 翻转流畅；同 F3 一样在输出时剥掉了 `.hf-stage-lockup` 的 `data-skeleton="stage"` 属性。 |
| **F7** | `frame-06-at-45.181s.png` | **❌ 中段 2.6 秒“空卡死窗”缺陷**：两张镜像卡片在 `2.45s` 入场，但 `Bought`/`Sell` 胶囊与 3 条触发条件被全部推迟至 `5.05s–5.85s`，导致帧内 `2.45s–5.05s`（含快照中点 `45.181s`）在旁白密集讲解期屏幕仅有两个空白方框。 |
| **F8** | `frame-07-at-52.363s.png` | **🟡 背景残影露角微瑕**：前景 `VALUE / QUALITY / TIMING / 1·2·3` 胶囊干净醒目，但退居背景的 `.f8-strip` 仅淡出至 `autoAlpha: 0.3` 并停在左上方，露出半截被前景边框裁断的重复文字。 |
| **F9** | `frame-08-at-58.016s.png` | **❌ 按钮初态漏藏导致“提前裸露再闪断重弹”**：`.f9-cta-pill` 在 `t=2.6s` 的 `fromTo` 传了 `immediateRender: false` 且未在 `t=0` 设 `autoAlpha: 0`，导致 `1.9s–2.6s` 按钮提前 100% 裸露（快照 `2.554s` 处标题与按钮间留出副标题空洞），到 `2.6s` 闪灭归零后再弹一次。 |

---

## 3. 下一轮完整可执行优化方案（P0 / P1 / P2）

> **策略红线守卫（全程严禁突破）**：
> 1. 严格维持全链路各阶段 `effort` 档位与 `max_output` / `MAX_THINKING_TOKENS` 上限不变（`storyboard=high/16000`、`visual_design=medium/24000`、`visual=medium/20000`、`frame_html=medium/48000`、`hedge=low/23999`、`verify=medium/32000`）。
> 2. `frame-worker-card.md` 严格保持 **`<= 8,000 B`**（当前 `7,985 B`，仅余 `15 B`；**本轮所有静态校验与提示词修正均下沉至 `frame-selfcheck.mjs`、`frame_html.py` 与 `visual.py`，对 `frame-worker-card.md` 保持 0 字节净增**）。
> 3. 所有涉及 `skills/` 下被 `.claude/skills/` 镜像的文件，若发生任何改动必须通过 `cmp -s` 字节级一致性校验。

---

### P0-1：重构 `verify` 执行拓扑——去重双重 `lint`、剔除 `captions` 冗余中点、首轮并行化机械与视觉门禁（预计端到端立省 **`~22–24s`**）

- **问题定位**：
  1. `verify-report.mjs` L119 独立调用 `npx hyperframes lint . --json`（实测 `3.86s`），紧接着 L191 调用 `npx hyperframes check . --json`（实测 `24.51s`），而 `check --json` 返回体 `json.lint` 已完整内含同一套 `@hyperframes/lint` 扫描结果，每轮白跑一次 `npx` + AST 解析（`3.86s`）；
  2. `frame-midpoints.mjs` L27–L48 未过滤 `id="el-captions"` / `compositions/captions.html`，多输出一个全片中点 `30.285s`（与 F5 中点 `30.524s` 仅隔 `0.24s`），白截第 10 张图并多生成一张 `contact-sheet-2.jpg`（`~1.5s`）；
  3. 当前首扫机械通过率已极高，但 `verify-all.mjs` L225 仍严格串行执行 `mechanicalGate()`（去重 lint 后约 `~26s`）与 `visualGate()`（9 张图约 `~16s`），两次独立打包字体、启动 Chrome、预渲染 WebGL 转场叠加耗时 `~42–50s`。
- **目标文件**：
  1. `/app/scripts/frame-midpoints.mjs`（L32–L47）
  2. `/app/scripts/verify-report.mjs`（L116–L216）
  3. `/app/scripts/verify-all.mjs`（L167–L236）
  4. `/app/test/test_verify_check_parse.mjs`
- **精确修改内容**：
  1. **`frame-midpoints.mjs` 排除字幕合成层**：
     ```javascript
     const srcM = attrs.match(/\bdata-composition-src="([^"]+)"/);
     if (!srcM) continue;
     const compId = idm?.[1] ?? "";
     if (compId === "captions" || /(?:^|\/)captions\.html$/i.test(srcM[1])) continue;
     ```
  2. **`verify-report.mjs` 复用 `check --json` 内嵌的 `json.lint`（保留 fallback）**：
     - 先运行 `npx hyperframes check . --json`；若 `json && json.lint && Array.isArray(json.lint.findings)` 存在，直接用 `json.lint` 填充 `lint` 报告段（省去独立 `npx hyperframes lint` 的 `3.86s`）；仅当 `check` JSON 缺失 `.lint` 字段时才回退调用独立 `npx hyperframes lint . --json`，保证输出格式与错误统计 100% 兼容。
  3. **`verify-all.mjs` 首轮并行运行 `mechanicalGate` 与 `visualGate`（严格保持契约不变）**：
     - 将 `verify()` 改为异步 `async function verify()`：当 `phase === "verify"` 或 `phase === "all"` 时，通过异步 `spawn` 同时启动：
       - 任务 M：`node /app/scripts/verify-report.mjs --videodir <videodir>`
       - 任务 V：`frame-midpoints.mjs` → `npx hyperframes snapshot ... --no-end --describe false` → `verify-pixels.py`
     - **输出与退出码契约守卫**（确保上游 `verify.py` 零感知）：等待 M 完成后先原样打印 M 的输出；若 `M.status !== 0`，丢弃 V 的输出（如有残留快照顺手清理 `snapshots/`）并立即按原逻辑打印 `"mechanical gate FAIL ... visual gate not opened"` 返回 `M.status`；仅当 `M.status === 0` 时，紧接着打印 V 的缓冲输出与 `VISUAL_GATE: PASS/FAIL` 并返回 V 的退出码。

---

### P0-2：压降 `frame_html` 复杂图表/SVG 帧（`dataviz-countup`）的 Thinking 代码预演长尾（预计立省 **`~45–55s`** + 省 **`~35k–45k` Output Tokens** + 消除对冲）

- **问题定位**：
  - `6b0d1517` 中 `frame_html` 阶段耗时从 `93.4s` 反弹至 `140.9s`，根源集中在两个 `dataviz-countup (Adapt)` 帧：**F4**（`134.6s` / `18,497` thk / `63.7k` 思考字符 / `50` 行草稿代码，触发 121s 对冲）与 **F5**（`105.6s` / `14,173` thk / `46.6k` 思考字符 / `62` 行草稿代码）。
  - 审计两帧 Claude JSONL 思考轨迹可见：当 `visual` 要求单帧同时实现“横向相机推拉轨道（`gauge-track` `xPercent` 计算）+ 多枚自定义 SVG 弧线/波形/折线坐标”时，模型在 `<thinking>` 内把 SVG `viewBox` 几何坐标、CSS 规则块和完整 `<template>` 反复推演预写了 3–4 遍。
- **目标文件**：
  1. `/app/html_utility/frame_html.py`（L962–L966、L1016–L1022）
  2. `/app/html_utility/visual.py`（L1050–L1058）
  3. `/app/test/test_visual_driver.py`
- **精确修改内容**（**严守 `effort=medium` 与 `MAX_THINKING_TOKENS=48000` 不变**）：
  1. **`frame_html.py` `_worker_prompt` 近因位升级“禁预写 SVG/HTML/GSAP”硬纪律**：
     - 将 L962–L966 更新为：
       ```python
       f"- Thinking discipline: cap planning at <=12 short bullets (element roles + "
       f"scene timestamps ONLY, <=400 words total) — NEVER draft CSS rules, HTML tags, "
       f"SVG `<path d=\"…\">` / `viewBox` coordinate math, or GSAP `tl.*` calls inside "
       f"thinking; use static CSS grid/flex (no `xPercent` track-panning math) and "
       f"simple round SVG viewBox coords (`0 0 100 100` or `0 0 400 160`) directly on "
       f"the first pass, then emit `<template>…</template>` immediately.\n"
       ```
  2. **`visual.py` Phase B 限制 `dataviz-countup` 在 `#stage-card` 内的复合度**：
     - 在 L1055 qualitative 图表指引处补充一句：
       ```text
       When adapting `dataviz-countup` inside `#stage-card`, keep all 2–3 gauges/bars in a single static side-by-side row (CSS grid, camera fixed — NEVER choreograph horizontal camera-pan traversal across off-card instruments or multi-axis custom chart grids).
       ```

---

### P0-3：关闭 `visual` Phase B 无效 `5.0s` 预热等待，收紧 `frame_html` 预热窗口（零风险立省 **`~8.0–8.5s`**）

- **问题定位**：
  - `visual.py` L43 设 `DEFAULT_PREFIX_WARMUP_SECONDS = 5.0`，F1 先跑 5 秒再放行 F2–F9，但 `deepseek-v4.1-flash` 上 F1–F9 全部仅命中 `cache_read=768`（共享用户前缀命中 `0`），白等 **`5.0s`**；
  - `frame_html.py` L359 设 `DEFAULT_PREFIX_WARMUP_SECONDS = 5.0`（沿用旧慢速模型参数），而 `deepseek-v4.1-flash` 处理 F1 `9.6k` prefill 建缓存仅需 `<1.0s`。
- **目标文件**：
  1. `/app/html_utility/visual.py`（L43）
  2. `/app/html_utility/frame_html.py`（L359）
- **精确修改内容**：
  1. `visual.py` L43：`DEFAULT_PREFIX_WARMUP_SECONDS = 0.0`（保留环境变量 `HTMLVIDEO_PREFIX_WARMUP_SECONDS` / `HTMLVIDEO_VISUAL_PREFIX_WARMUP_SECONDS` 覆盖能力）；
  2. `frame_html.py` L359：`DEFAULT_PREFIX_WARMUP_SECONDS = 1.5`（既确保 F2–F9 100% 稳定命中 `6,912` 前缀缓存，又直接削减 `3.5s` 串行空等）。

---

### P1-1：补强 `frame-selfcheck.mjs` 四项静态门禁（封堵 F3/F6 绕过漏洞，根治 F9 闪断、F5 糖果色正文与 F7 空卡死窗）

- **问题定位**：
  1. F3/F6 剥掉 `data-skeleton="stage"` 绕过 `shared_stage_script_mutation`；
  2. F9 `.f9-cta-pill` 在 `t=2.6s` 使用 `fromTo(..., { immediateRender: false })` 且无 `t=0` 隐藏，导致提前裸露 `0.7s` 后闪断重弹；
  3. F5 `.ctt-steep` 使用 `color: #E85D4E` 珊瑚红正文字色；
  4. F7 左右卡片在 `2.45s` 入场，内部全部胶囊与文字迟至 `5.05s+` 才显现，造成 `2.6s` 空框死窗。
- **目标文件**：
  1. `/app/scripts/frame-selfcheck.mjs`
  2. `/app/test/test_frame_packets.mjs`
- **精确修改内容**：
  1. **门禁修补 1：拓宽 `shared_stage_script_mutation` 触发条件（L799）**：
     ```javascript
     if (/(?:\bdata-skeleton\s*=\s*["']stage["']|\bhf-stage-lockup\b|\bdata-stage-layout\s*=)/i.test(tplHtml)) {
     ```
     无论模型是否保留 `data-skeleton="stage"`，只要页面含共享舞台顶栏 `.hf-stage-lockup` / `data-stage-layout`，一律严格拦截任何针对 `.hf-stage-*` / `[data-slot-index` 的脚本改写。
  2. **新增门禁 2：`fromto_immediate_render_false_unhidden`（拦截 F9 闪断重弹）**：
     - 扫描内联 `<script>` 中的 `.fromTo(targetSel, fromVars, toVars, pos)` 调用：当 `fromVars` 含 `(?:autoAlpha|opacity)\s*:\s*0(?![.\d])`、`toVars` 含 `immediateRender\s*:\s*false`，且 `pos` 为数值 `> 0.15`（或指向非 `0` 的场景标签如 `"scene2"` / `"scene3"`）时：
       - 检查 `targetSel` 是否在 `<style>` 中声明了 `opacity: 0` / `visibility: hidden`，或在 `<script>` 的 `t=0` 处有 `tl.set` / `gsap.set` 赋予 `autoAlpha: 0` / `opacity: 0`（豁免同一目标在 `< pos` 时间点已先做过退场隐藏如 F6 `.s6-verdict-buy` 已在 L156 `tl.set(".s6-verdict-buy", { autoAlpha: 0 }, 0)` 的合法情形）；
       - 若均缺失，报 `[FAIL] ... (fromto_immediate_render_false_unhidden)`，提示移除 `immediateRender: false` 或补 `tl.set(sel, { autoAlpha: 0 }, 0)`。
  3. **新增门禁 3：`candy_text_on_light_surface`（拦截 F5 珊瑚红正文字色）**：
     - 在 `<style>` 规则块中扫描前景属性 `(?:^|[;{]\s*)color\s*:\s*(#[0-9a-fA-F]{6})\b`：若色值命中糖果色板（`#E85D4E`、`#F2D160`、`#C4D94E`、`#A8E6CF`、`#F5B895`、`#C5B5E0`、`#8BB4F7`、`#A06CE8`），且同一规则块未声明深色背景（`#1A1A1A` / `#1E1E1E` / `#000000`），报 `[FAIL] ... (candy_text_on_light_surface)`，提示正文字色必须使用深色 `#1A1A1A`（糖果色仅用作胶囊/徽章 `background` 填充）。
  4. **新增门禁 4：`empty_card_dead_window`（拦截 F7 空框等待 >1.8s）**：
     - 在 `<script>` 中提取入场动画（`fromTo`/`from` 含 `autoAlpha: 0` 或 `opacity: 0` 或屏幕外位移 `x`/`y`）：若某卡片容器选择器（匹配 `card|panel|left|right|col|pane`，排除 `#stage-card` / `.bg`）在 `t_card` 入场，且 `<template>` 中该卡片内部存在 `>= 2` 个子文本元素，而这些子元素的最早显现时间 `min(t_child)` 满足 `min(t_child) - t_card > 1.8`，报 `[FAIL] ... (empty_card_dead_window)`，提示卡片标题或首行内容须随卡片同步或在 `<= 0.5s` 内显现，严禁空框停留超过 `1.8s`。

---

### P1-2：清理 `visual.py` 与 `frame_html.py` 四处上游语义诱导与旧指令冲突

- **目标文件**：
  1. `/app/html_utility/visual.py`（L516–L539、L1043–L1050）
  2. `/app/html_utility/frame_html.py`（L924–L930、L1027–L1033）
  3. `/app/test/test_visual_driver.py`
- **精确修改内容**：
  1. **补全全量糖果色禁作正文字色列表**：
     - 将 `visual.py` L517、L1046 与 `frame_html.py` L1027 中的 `(yellow/lime/mint/peach)` 统一修正为全量糖果色板：`(ALL candies — coral #E85D4E, yellow, lime, mint, peach, lavender, sky, violet — are for pill/badge/bar FILLS only, NEVER CSS text color on white/cream surfaces)`。
  2. **彻底清除共享舞台“帧内打勾”残留描述**：
     - `visual.py` Phase A L529–L536：明确每个帧拥有唯一静态顶栏槽位状态（`dim` / `active` / `done`），严禁写出 `"slot X active then done on F3"` 这类帧内变迁描述；
     - `frame_html.py` L925–L929：删除 *"every slot already contains both `.hf-stage-dot` and `.hf-stage-check`, so checking off a slot only toggles their display/color or calls `__hf.draw` on the existing `.hf-stage-check path`"*，改为 *"`.hf-stage-lockup` and its `[data-slot-index]` states are READ-ONLY per frame — keep `data-skeleton=\"stage\"` intact and NEVER target `.hf-stage-*` or `[data-slot-index]` in `<script>`"*。
  3. **消除上游空卡分镜与背景半透明叠字（F7 / F8 / F3 胶囊内边距）**：
     - `visual.py` Phase B L1050 后补充：`When a split/comparison card arrives in Scene 1/2, its header pill or primary label MUST arrive with the card (<=0.4s) — never park empty bordered cards on screen waiting until Scene 3 for all text. When a prior strip/lockup recedes into the background behind a new centered card, fade it to autoAlpha <= 0.10 or clear the center card's bounds so old text never peeks out clipped behind the new card edge.`
     - `frame_html.py` L1030 补充内联高亮胶囊内边距细则：`inline highlight pills around serif words MUST include vertical padding (e.g. padding: 0.08em 0.45em, line-height >= 1.15) so ascenders never touch the 2px border`。

---

### P2-1：基础设施与传输链路加固（GPU 探针告警自愈 + QUIC 大文件超时上调）

- **目标文件**：
  1. `/app/html_utility/render.py`（L13–L45）
  2. `/app/htmlvideo_task.py`（L374–L391）
  3. QUIC Sidecar（`192.168.3.7:8470` 配置）及 `/app/utility/quic_http_transport.py`（L144–L148）
- **精确修改内容**：
  1. **`render.py` `gpu_available()` 增加 1 次瞬时重试与显式降级告警日志**：
     - 若首次 `nvidia-smi -L` 非 0 或异常，`time.sleep(1.0)` 重试 1 次；若仍失败，通过 `logger.warning` 明确打印 `returncode`、`stdout`、`stderr`（例如 `"GPU probe failed (rc=%s, err=%s); falling back to CPU software render (+~45s slower)"`），彻底告别静默软渲染回退。
  2. **`htmlvideo_task.py` 收敛无谓的 PyTorch CUDA 上下文触碰**：
     - L375 / L385 在调用 `torch.cuda.synchronize()` 前先检查 `torch.cuda.is_initialized()`（`htmlvideo` 主进程本身全部走远程 LLM/TTS 与外部 CLI，未初始化本地 PyTorch 模型时无需强行初始化 CUDA 上下文，避免宿主机 GPU 繁忙时抛出误导性异常）。
  3. **QUIC Sidecar 超时阈值调优（消除 >11 MiB 视频必现 504 降级）**：
     - 将 `192.168.3.7:8470` QUIC sidecar `/upload` 内部流超时由当前约 `~5s` 上调至 **`20s`**，使 `12–25 MiB` 的高动态视频也能在 `4.5–8s` 内走 QUIC 一次直传成功，无需每次先等 `5.5s` 504 再走 `7.8s` `rsync`（合计 `13.3s`）。
  - *（注：本轮保持 TTS 默认并发度为 `2` 不变，暂不调整 `HYPERFRAMES_TTS_CONCURRENCY`。）*

---

## 4. 实施顺序、验收命令与量化收益预测

### 4.1 标准实施与回归验证命令

```bash
# Step 1: 落地 P0-1 (frame-midpoints 过滤 captions + verify-report 复用 check.lint + verify-all 首轮并行门禁)
node /app/scripts/frame-midpoints.mjs --videodir /app/videos/2026-11-30/userclm17956083283637832/6b0d15171cd4c5b0
# 预期：仅输出 9 个帧中点（不再含 captions 的 30.285s）

# Step 2: 落地 P0-2 / P0-3 / P1-1 / P1-2 / P2-1 (静态门禁 + 提示词消歧 + 预热参数 + GPU 探针日志)
wc -c /app/skills/aiflow-build-frame-html/sub-agents/frame-worker-card.md
# 预期：7985 <= 8000 B（零膨胀）
cmp -s /app/skills/aiflow-build-frame-html/sub-agents/frame-worker-card.md /app/.claude/skills/aiflow-build-frame-html/sub-agents/frame-worker-card.md
cmp -s /app/skills/media-use/audio/scripts/audio_aiflow.mjs /app/.claude/skills/media-use/audio/scripts/audio_aiflow.mjs

# Step 3: 历史真实缺陷样本回放验证（确保 6b0d1517 F5/F7/F9 缺陷 100% 检出，F1/F2/F4/F6/F8 健康帧 0 误报）
for f in /app/videos/2026-11-30/userclm17956083283637832/6b0d15171cd4c5b0/compositions/frames/*.html; do
  echo "=== $(basename "$f") ==="
  node /app/scripts/frame-selfcheck.mjs "$f" || true
done
# 预期：精准拦截 05 (candy_text_on_light_surface)、07 (empty_card_dead_window)、09 (fromto_immediate_render_false_unhidden)，其余 6 帧全部 PASS；且对 03/06 模拟注入 tl.set('.hf-stage-slot',...) 必须触发 shared_stage_script_mutation

# Step 4: 全量单元与集成测试回归
node /app/test/test_frame_packets.mjs
node /app/test/test_verify_check_parse.mjs
python3 -m unittest discover -s /app/test -p "test_*.py"

# Step 5: 实测 verify-all 首轮并行门禁耗时与退出码契约
time node /app/scripts/verify-all.mjs --videodir /app/videos/2026-11-30/userclm17956083283637832/6b0d15171cd4c5b0 --phase verify
# 预期：rc=0，包含 VISUAL_GATE: PASS，耗时由 ~50.8s 降至 ~26–29s
```

### 4.2 阶段性量化收益预测（以 9 帧同规模任务 + `deepseek-v4.1-flash` + 正常 GPU + TTS 并发 `2` 为基准）

| 指标 | 上轮 `6b0ad9c1` | 本次 `6b0d1517` (实测无 GPU) | 本次 `6b0d1517` (同 GPU 口径) | **落地本方案 P0~P2 后预期 (TTS=2)** |
|---|---:|---:|---:|---:|
| **`init` + `storyboard`** | `37.9s` | `23.9s` | `23.9s` | **`~24s`** |
| **`max(audio, Phase A)` + `Phase B`** | `150.0s` (`103.9+46.1`) | `82.7s` (`61.8+20.9`) | `82.7s` | **`~77s`（省 Phase B `5s` 预热）** |
| **`frame_html` (9 帧并行)** | `93.4s` | `140.9s` (F4 长尾+对冲) | `140.9s` | **`~72–82s`（消除 SVG 长尾 + 预热 `1.5s`）** |
| **`verify`** | `74.6s` (R2 过) | `54.8s` (首扫过) | `54.8s` | **`~30–33s`（去重 lint + 双门禁并行）** |
| **`render` (GPU 16 workers)** | `47.0s` | `93.6s` *(软渲染)* | `~47.0s` | **`~45–48s`（GPU 探针重试保底）** |
| **端到端总耗时** | `409.1s` (`6.82m`) | `396.7s` (`6.61m`) | `~350.1s` (`5.84m`) | **`~250–265s` (`~4.2–4.4m`, 较 `350s` 再降 ~26%)** |
| **全流程 Output Tokens** | `153.0k` | `149.0k` (+对冲空烧) | `149.0k` | **`~105k–115k`（较本次净降 `~23–30%`，0 对冲）** |
| **成片视觉与契约良率** | F1 右偏 + F4 篡改 + F2 空行 | F7 空卡 + F9 闪断 + F5 红字 + F3/F6 绕过 | 同左 | **全部静态门禁拦截 + 上游消歧，首扫直过** |


---

## 5. 本轮改造落地与回归验证记录（2026-12-01 已落地）

> **策略红线复核**：全链路 `effort` / `MAX_THINKING_TOKENS` 零改动；`frame-worker-card.md` 实测 **`7,985 B <= 8,000 B`**（零膨胀）；TTS 并发度保持 `2` 不变；`skills/` 与 `.claude/skills/` 下 `frame-worker-card.md` 与 `audio_aiflow.mjs` 双副本 `cmp -s` 字节一致。

### 5.1 已修改文件清单
1. **P0-1（`verify` 去重双重 `lint` + 过滤 `captions` 冗余中点 + 首轮双门禁并行）**：
   - `/app/scripts/frame-midpoints.mjs`：过滤 `id="el-captions"` / `captions.html`，仅输出 9 个有效帧中点（消除冗余第 10 帧与 `contact-sheet-2.jpg`）。
   - `/app/scripts/verify-report.mjs`：优先复用 `npx hyperframes check . --json` 返回体中的 `json.lint`，省去独立 `npx hyperframes lint` 重复执行（缺失时保留自动回退）。
   - `/app/scripts/verify-all.mjs`：默认并行运行 `mechanicalGate`（`verify-report.mjs`）与 `visualGate`（`midpoints` → `snapshot` → `verify-pixels.py`），严格保持原有退出码与 stdout 契约（机械门禁失败时立即中止视觉门禁并屏蔽 `VISUAL_GATE` 输出；保留 `HTMLVIDEO_VERIFY_PARALLEL=0` 回退开关）。
2. **P0-2 & P0-3 & P1-2（收敛 SVG 长尾思考 + 预热窗口调优 + 提示词消歧）**：
   - `/app/html_utility/visual.py`：`DEFAULT_PREFIX_WARMUP_SECONDS` 由 `5.0 → 0.0`；补全全量糖果色禁作白/米底正文字色、约束共享舞台单帧静态槽位、限制 `dataviz-countup` 为静态 CSS grid（禁用横向相机轨推拉）、禁止空卡死窗与退场残影叠字。
   - `/app/html_utility/frame_html.py`：`DEFAULT_PREFIX_WARMUP_SECONDS` 由 `5.0 → 1.5`；清理 `.hf-stage-check` 帧内打勾残留指令并要求保留 `data-skeleton="stage"`；强化近因思考纪律（`<=12` 条要点，严禁在 thinking 内预写 CSS/HTML/SVG `<path>` 坐标或 GSAP 脚本）；补全全量糖果色禁作正文与衬线高亮胶囊上下内边距指引。
3. **P1-1（`frame-selfcheck.mjs` 四项静态门禁加固）**：
   - `/app/scripts/frame-selfcheck.mjs`：拓宽 `shared_stage_script_mutation` 触发条件至 `.hf-stage-lockup` / `data-stage-layout`（封堵 F3/F6 剥离 `data-skeleton="stage"` 绕过漏洞）；新增 `fromto_immediate_render_false_unhidden`（拦截 F9 闪断重弹）、`candy_text_on_light_surface`（拦截 F5 珊瑚红正文字色）、`empty_card_dead_window`（基于真实标签栈拦截 F7 2.6s 空卡死窗）。
   - `/app/test/test_frame_packets.mjs` & `/app/test/test_visual_driver.py`：补充上述全部门禁、`frame-midpoints` 过滤 `captions` 及预热/提示词断言单测。
4. **P2-1（GPU 探针重试告警 + CUDA 清理守卫；不含 `HYPERFRAMES_TTS_CONCURRENCY=3`）**：
   - `/app/html_utility/render.py`：`gpu_available()` 失败时增加 1 次 `1.0s` 退避重试，并输出显式 `WARNING` 降级日志。
   - `/app/htmlvideo_task.py`：`torch.cuda.synchronize()` 清理前增加 `torch.cuda.is_initialized()` 守卫。
   - *（注：QUIC Sidecar `192.168.3.7:8470` 超时参数位于宿主机/独立侧车服务配置，不在 `/app` 仓库内，需在侧车部署侧调整。）*

### 5.2 实测验证结果
- **`verify-all --phase verify` 实测基准（`6b0d15171cd4c5b0`）**：**`real 26.22s`**（较改造前 `50.8s` **立省 `24.6s` / `-48.4%`**），输出 `9` 张快照 + 单张 `contact-sheet.jpg`，`VISUAL_GATE: PASS`，`rc=0`。
- **`6b0d1517` 全量 9 帧回放 `frame-selfcheck.mjs`**：精准拦截 **F5**（`candy_text_on_light_surface`）、**F7**（`empty_card_dead_window`：`#f7-left` 2.60s / `#f7-right` 2.40s）、**F9**（`fromto_immediate_render_false_unhidden`），其余 6 帧全部 `PASS`（0 误报）。
- **`6b0ad9c1` 全量 9 帧回放 `frame-selfcheck.mjs`**：精准拦截 **F1**（`uncentered_left_50_element` + `aria_hidden_on_content_container`）与 **F4**（`shared_stage_script_mutation`），其余 7 帧全部 `PASS`（0 回归误报）。
- **JS 语法、双副本与单测**：`node --check`、`test_frame_packets.mjs`、`test_verify_check_parse.mjs`、`cmp -s` 双副本校验、`wc -c`（`7,985 B`）**全部 PASS**。
- **Python 单元测试**：`test_visual_driver`、`test_verify`、`test_claude_cli`、`test_storyboard_contract`（共 **239 tests**）+ `render.py` GPU 探针重试单测 **全绿通过**。
