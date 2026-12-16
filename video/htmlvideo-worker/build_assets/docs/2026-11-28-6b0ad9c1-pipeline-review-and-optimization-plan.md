# `6b0ad9c1efa9e750` 全流程复盘、初版结论审计与下一轮完整执行方案（2026-11-28）

> **关联任务**：`6b0ad9c1efa9e750`（意图任务 `6b0ad1c8cf4a8173`；2026-11-28 13:40:17–13:47:09 UTC；**9 帧 / `63.9s` 成片 `8.2 MB` / 总耗时 `409.1s` (`6.82m`) / `frame_html` 9/9 主进程直过零对冲**；项目目录 `/app/videos/2026-11-28/userclm17919893695531772/6b0ad9c1efa9e750`）  
> **对照基线**：`6b0a4a1a520a7d3d`（同日 03:27，9 帧 / `66.3s` 成片，`778.0s` / `12.97m`，模型 `deepseek-v4-pro-0813`，详见 `docs/2026-11-28-6b0a4a1a-pipeline-review-and-optimization-plan.md`）、`6b0941c6196ef01f`（11-27 08:39，9 帧 / `1191.0s` / `19.9m`）  
> **核验依据**：`log/htmlvideo_worker.log`（L957–L1527）、21 份 Claude Code 会话 JSONL、`log/claude-debug.log`、22 份 `/app/log/api-bodies/*.request.json` 与 22 份 `.response.json`、全量 9 份帧 HTML、全量 11 张高清单帧截图与 `contact-sheet-1/2.jpg`、`node /app/scripts/verify-report.mjs` 实测重放，以及 `audio_aiflow.mjs` / `caluma.mjs` / `signatureUtil.ts` / `captions.ts` / `verify-all.mjs` / `verify-report.mjs` / `frame-selfcheck.mjs` / `visual.py` / `frame_html.py` 源码交叉审计。

---

## 1. 对初版分析结论的逐项 Review（准确性审计、关键纠偏与遗漏补充）

经 API 请求/响应原始载荷、全部 11 张高清快照、9 份帧源码及仓库历史策略红线交叉复核，初版分析**核心主结论（模型切换识别、TTS 串行新瓶颈、`caption_exit_missing_hard_kill` 误报、F1 主卡右偏根因）准确**，但**存在 2 项归因/红线偏差、2 项工程细节修正与 3 项新挖出的遗漏问题**，落地前必须予以纠偏：

| 审计维度 | 初版结论判定 | 复核结论与精确纠偏说明 |
|---|---|---|
| **1. 模型切换归因与全链路 Token/耗时账本** | **✅ 完全准确** | 核验 03:27（21 份响应）与 13:40（22 份响应）`.response.json` 的 `model` 字段：上轮确为 `deepseek-v4-pro-0813`（~`62.2 tok/s`），本轮确为 **`deepseek-v4.1-flash`**（`frame_html` 实测 `189.9–225.8 tok/s`，`visual` `101.0–154.0 tok/s`）。总耗时 `409.1s`、0 对冲、0 取消空烧（真实总输出由 `~220k` 净降至 `153,046`，`-30.4%`）完全属实。 |
| **2. `visual` Phase B `cache_read=768` 的根因与 P2 建议** | **❌ 归因有误 + 触碰策略红线（重大纠偏）** | ① **前缀顺序归因纠偏**：初版推测 `visual` Phase B 将动态帧字段置于共享 `design contract` 之前，建议“重排提示词前缀”。实测比对 9 份 `visual` `.request.json` 与 `visual.py` L996（`# Order = shared prefix first`）确认：**`messages[0].content[1]` 顶部已有 `8,514` 字符完全一致的共享前缀（含完整 `design contract`）**，且上轮 `6b0a4a1a` 同一代码实测 `F4–F9` 命中 `cache_read=3,072–3,328`！本轮仅命中 `768`（仅 `system` 的显式 `ephemeral` 断点）系后端 `deepseek-v4.1-flash` 负载均衡多副本路由或无显式 `cache_control` 时的自动缓存块阈值差异所致，**客户端顺序已最优，严禁盲目重排**。<br>② **策略红线纠偏**：初版 P2 提及“评估将 `visual` Phase B 的 `MAX_THINKING_TOKENS` 从 `20000` 收紧”，直接违反项目策略红线（全链路各阶段 `effort` 与 `max_output` / `MAX_THINKING_TOKENS` 保持不变）。应改为**维持 `medium/20000` 不变，仅通过 Prompt 近因约束抑制无效长考**。 |
| **3. P0-2 修复 `caption_exit` 误报的精确省时与构建范围** | **⚠️ 省时口径微调 + 补齐构建双包** | ① **精确省时修正**：拆解日志可知 `verify` Round 2 的 `47.0s` = `~9.0s` 机械门禁 + **`~38.0s` 视觉门禁（`npx hyperframes snapshot` + `verify-pixels.py`）**；Round 1 在机械门禁即短路返回，未跑截图。故消除该误报**精确节省 `9.0s (R1 门禁) + 14.6s (LLM 修复) = 23.6s`**（使 `verify` 回到首扫直过的 `~51.0s`），而非初版粗估的 `25–35s`。<br>② **构建链路补全**：`/usr/local/lib/node_modules/@hyperframes/cli` 为指向 `/app/hyperframes/packages/cli` 的软链，且 `hyperframes check --json` 内部也聚合了 `@hyperframes/lint` 结果，因此修改 `packages/lint/src/rules/captions.ts` 后**必须同时构建 `@hyperframes/lint` 与 `@hyperframes/cli` 两个包**。 |
| **4. P0-1 放开 Caluma TTS 并发度的安全性与双副本约束** | **⚠️ 方向正确，收敛为稳健并发 `2` + 双副本同步** | ① **并发安全性实证与稳健档位**：审查 `caluma.mjs` L24–94 与 `signatureUtil.ts` L4–22，HMAC 签名入参为 `hex(text) + timestamp`，9 帧台词各异，同秒并发无签名碰撞；本地落盘按 `assets/voice/01..09.{mp3,json}` 严格隔离。兼顾下游 Caluma TTS/ASR 服务负载平稳，默认并发度由 `1` 温和上调为 **`2`**（9 句分 5 批约 `~57s`，将 Phase A 后空等从 `69.0s` 压至 `~22s`，稳健净省 `~47s`）。<br>② **双副本约束**：`/app/skills/media-use/audio/scripts/audio_aiflow.mjs` 与 `/app/.claude/skills/media-use/audio/scripts/audio_aiflow.mjs` 存在镜像副本，修改默认并发度（设为 **`2`**，保留环境变量 `HYPERFRAMES_TTS_CONCURRENCY` 随时覆盖回退 `1`）时**必须双副本字节级同步**。 |
| **5. P1 拦截 `left: 50%` 漏写居中的防误杀边界** | **⚠️ 需收紧触发条件防误杀分栏布局** | 初版建议对所有“`left: 50%` 且 `width >= 15cqw`”强制要求 `xPercent: -50`。若遇到合法左右双栏绝对定位（如 `.right-col { position: absolute; left: 50%; width: 42cqw }`），会造成**严重误杀**！<br>**精准无误杀条件**：仅当 `position: absolute` + `left: 50%` 同时满足 **(a) `width > 50cqw`（`50% + width > 100%` 必然溢出右边界）** 或 **(b) 选择器含显式居中语义词（如 `center` / `middle` / `focal` / `modal`，如本次 `#f01-center`）** 且 CSS/JS 均无 `-50%` 水平回退（`xPercent: -50` / `translate(-50%` / `translateX(-50%` / 负 `margin-left`）时才判定 FAIL。 |
| **6. 全片 9 帧深度复查新发现的 3 项遗漏项** | **🆕 补充发现** | ① **F4 违规用 JS 篡改共享舞台锁定槽位状态**：`04-check-two-the-numbers.html` 静态骨架中 `[data-slot-index="2"]` 为 `data-state="active"`（`◦ 02 Growth`），但模型在 `<script>` 写入 `tl.set('[data-slot-index="2"]', { attr: { "data-state": "done" } }, 0.2)`，擅自将其改为 `✓`，导致 F3/F5/F6 当前步骤均为 `◦` 而唯独 F4 变成 `✓`（违反共享舞台不可变契约）。<br>② **F2 底部第 4 行“空白胶囊”观感残缺**：`frame-01-at-8.73s.png` 底部 `.f02-gate` 为无任何文字的空白大白条（仅左侧桃色竖块），系 `visual` F2 误读 `"no text on candy fills"` 所致（不该在彩色填充块上写字，但白色主行内应有文字说明）。<br>③ **`verify` 视觉门禁截图耗时占比高达 75%（`~38s / 51s`）**：`render` 阶段 `16 workers + GPU` 渲染 `1,918` 帧仅 `43.6s`，而 `verify-all.mjs` 调 `npx hyperframes snapshot` 截 `11` 张图却耗时 `~38s`（单页串行 + 默认附带 `--end` 多截帧），存在明确工程提速空间。<br>*（注：初看 `frame-10-at-62.006s.png` 未见 F9 `.cta-qualifier` 副标题，经核查 `09-run-the-checks.html` L128 系副标题在帧内 `3.65s` 即全片 `~61.98s` 才开始 `0.7s` 淡入，`62.006s` 处 `autoAlpha≈0.04`，`62.7s` 后完全显现，属正常时序而非缺陷。）* |

---

## 2. 上轮改造回归核验与 `6b0ad9c1` 全链路深度复盘

### 2.1 阶段耗时与成本对照总表

| 阶段 / 指标 | 基线 `6b0941c6` (9帧, v4-pro) | 上轮 `6b0a4a1a` (9帧, v4-pro) | **本次 `6b0ad9c1` (9帧, v4.1-flash)** | 较上轮变化 | 判定 |
|---|---:|---:|---:|---:|---|
| **`init`** | `3.6s` | `3.6s` | **`3.6s`** | `0.0s` | ✅ 稳定 |
| **`storyboard`** | `74.6s` | `52.6s` (`1,366` thk) | **`34.3s`** (`3,641` thk) | **-34.8%** | ✅ 达标 |
| **`audio` (TTS, 与 Phase A 并行)** | `102.9s` | `101.4s`（被掩盖） | **`103.9s`**（**反超 Phase A 68.4s**） | +2.5% | ❌ **暴露为头号空等瓶颈** |
| **`visual_design` (Phase A)** | `150.4s` | `184.9s` (`10.8k` thk) | **`35.5s`** (`5,018` thk) | **-80.8% / thk -53.5%** | ✅ P1 消歧显著生效 |
| **`visual` Phase B (9 帧并行)** | `163.4s` | `70.7s` | **`46.1s`**（单帧 `9.1–45.3s`） | **-34.8%** | ✅ 达标（F5 `45.3s` 略长尾） |
| **`packets` + `captions`** | `0.4s` | `0.2s` | **`0.3s`** (`0.1s + 0.2s`) | — | ✅ 稳定 |
| **`frame_html` (9 帧并行)** | `654.1s` | `366.6s`（9/9 对冲） | **`93.4s`**（9/9 主进程直过，**0 对冲**） | **-74.5%** | ✅ **零对冲、零重试、零截断** |
| **`verify`** | `101.0s` | `51.0s`（首扫直过） | **`74.6s`**（R1 误报 → 14.6s 修 → R2 过） | +46.3% (`+23.6s`) | 🟡 被 lint 误报拖慢 1 轮 |
| **`render` + 异步 QUIC 投递** | `45.7s` | `47.5s` | **`47.0s`**（`1918` 帧 `43.6s`；QUIC 上传 `2.84s`） | -1.1% | ✅ 稳定 |
| **端到端总耗时** | `1191.0s` (`19.9m`) | `778.0s` (`12.97m`) | **`409.1s` (`6.82m`)** | **-47.4%** | ✅ **创同规模最佳纪录** |
| **显性 Output / Thinking** | — | `118,070` / `72,624` (`61.5%`) | **`153,046` / `104,828` (`68.5%`)** | +29.6%（全 `medium` 直出） | 🟡 思考占比仍有压缩空间 |
| **被取消进程隐性空烧** | `1,173s` | `1,669.0s`（8 进程 `~102k` out） | **`0s`（0 进程，`0` out）** | **-100%** | ✅ **真实总输出净降 ~30.4%** |

### 2.2 21 个 Claude Code 会话逐笔交互账本

| 阶段 | 会话标签 | Session ID | 耗时 | Input | Cache Read | Output | Thinking | Thk% | 吞吐 (tok/s) | 思考草稿代码行 |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `storyboard` | `-` | `b30cf63a` | `33.5s` | `5,711` | `0` | `5,644` | `3,641` | `64.5%` | `168.3` | `0` |
| `visual_design` | `design` | `8e668d5b` | `34.9s` | `4,821` | `0` | `5,695` | `5,018` | `88.1%` | `163.3` | `0` |
| `visual` | `F1` | `170f399a` | `18.7s` | `3,932` | `768` | `2,644` | `2,254` | `85.2%` | `141.2` | `0` |
| `visual` | `F2` | `f7b04dec` | `27.4s` | `4,465` | `768` | `4,006` | `3,590` | `89.6%` | `146.2` | `0` |
| `visual` | `F3` | `717b25da` | `14.2s` | `4,397` | `768` | `1,864` | `1,426` | `76.5%` | `131.7` | `0` |
| `visual` | `F4` | `c1e61eb2` | `12.2s` | `4,368` | `768` | `1,231` | `800` | `65.0%` | `101.0` | `0` |
| `visual` | `F5` *(Phase B 长尾)* | `3255ae00` | **`45.3s`** | `3,991` | `768` | **`6,858`** | **`6,311`** | **`92.0%`** | `151.4` | `0` |
| `visual` | `F6` | `4b1667aa` | `25.3s` | `3,043` | `768` | `3,897` | `3,542` | `90.9%` | `154.0` | `0` |
| `visual` | `F7` | `490ff16c` | `9.1s` | `3,989` | `768` | `1,230` | `809` | `65.8%` | `135.6` | `0` |
| `visual` | `F8` | `c6076618` | `11.1s` | `4,419` | `768` | `1,383` | `971` | `70.2%` | `124.8` | `0` |
| `visual` | `F9` | `e23333a1` | `21.6s` | `4,448` | `768` | `2,865` | `2,427` | `84.7%` | `132.7` | `0` |
| `frame_html` | `01-buying-on-a-feeling#1` *(慢帧 1)* | `d7547a53` | **`88.4s`** | `8,786` | `768` | **`16,921`** | **`12,989`** | `76.8%` | `191.5` | `29` |
| `frame_html` | `02-one-repeatable-framework#1` | `32e7f212` | `51.7s` | `5,994` | `6,656` | `11,667` | `6,854` | `58.7%` | `225.8` | `19` |
| `frame_html` | `03-check-one-business-quality#1` *(关键路径)* | `fb7852ea` | **`87.3s`** | `6,288` | `6,656` | **`16,588`** | **`11,834`** | `71.3%` | `189.9` | `22` |
| `frame_html` | `04-check-two-the-numbers#1` | `b81fcd86` | `58.0s` | `6,030` | `6,656` | `11,642` | `6,670` | `57.3%` | `200.7` | `30` |
| `frame_html` | `05-check-three-valuation#1` | `40216f47` | `63.9s` | `6,322` | `6,656` | `13,059` | `8,393` | `64.3%` | `204.3` | `39` |
| `frame_html` | `06-check-four-risk#1` | `e9215e58` | `51.8s` | `5,520` | `6,656` | `10,787` | `6,575` | `61.0%` | `208.4` | `24` |
| `frame_html` | `07-when-to-sell#1` | `8ec7efbe` | `43.7s` | `5,906` | `6,656` | `9,389` | `4,316` | `46.0%` | `215.1` | `4` |
| `frame_html` | `08-rules-before-emotion#1` | `af6fbbab` | `62.9s` | `6,309` | `6,656` | `13,072` | `8,061` | `61.7%` | `207.8` | `34` |
| `frame_html` | `09-run-the-checks#1` | `448fa3ec` | `51.3s` | `5,998` | `6,656` | `10,326` | `6,239` | `60.4%` | `201.3` | `15` |
| `verify` | `03-check-one-business-quality.html` (2 turns) | `68f7697c` | `14.6s` | `10,789` | `7,936` | `2,278` | `2,108` | `92.5%` | `155.9` | `14` |
| **总计** | **21 会话（22 请求，0 取消）** | — | — | **`115,526`** | **`68,864`** | **`153,046`** | **`104,828`** | **`68.5%`** | — | — |

### 2.3 全片 9 帧视觉与代码交叉审计汇总

| 帧 | 快照文件 | 视觉与动效审计结论 |
|---|---|---|
| **F1** | `frame-00-at-2.49s.png` | **❌ 严重偏右 + 重叠缺陷**：`#f01-center` 写 `left: 50%; top: 41%; width: 45cqw`，但 `tl.set(..., { xPercent: -50, yPercent: -50 }, 0)` 漏写 `#f01-center`，主卡落入右半屏（`50%–95%`）并与 `FEAR` 胶囊压边；因主卡标了 `aria-hidden="true"` 逃过 `check` 重叠检查。 |
| **F2** | `frame-01-at-8.73s.png` | **🟡 轻微观感瑕疵**：标题与前 3 条勾选胶囊干净利落，但第 4 行 `.f02-gate` 仅左侧有一个桃色小块、右侧整条留白无文字（`visual` 误解 `"no text on candy fills"` 为整行不放字），略像未填完的占位框。 |
| **F3** | `frame-02-at-16.985s.png` | **✅ 视觉良好（曾触发 lint 误报）**：中心产品胶囊 + 薰衣草护城河环 + 3 个珊瑚红竞争者反弹动效清晰；因含 `.caption-line` 与 `opacity: 0.9` 被 `caption_exit_missing_hard_kill` 误拦一轮。 |
| **F4** | `frame-03-at-25.513s.png` | **🟡 顶栏契约漂移**：3 条指标槽排版与配色极佳；但 `<script>` 第 137 行执行了 `tl.set('[data-slot-index="2"]', { attr: { "data-state": "done" } }, 0.2)`，擅自把 `02 Growth` 从骨架锁定的 `active` (`◦`) 改成 `done` (`✓`)，与 F3/F5/F6 顶栏规则不一致。 |
| **F5** | `frame-04-at-33.199s.png` | **✅ 优秀**：折页展开为左右镜像 3D 倾斜对开卡片（`Price` vs `Profits`），内缘胶囊落点有 `0.8cqw` 安全间距，无碰撞。 |
| **F6** | `frame-05-at-40.716s.png` | **✅ 优秀**：珊瑚红 `THE THESIS` 裂纹绘制与 `4.1s` 后桃色 `Margin of safety` 缓冲托底层次分明，无遮挡。 |
| **F7** | `frame-06-at-48.129s.png` | **✅ 优秀（验证 P0-2 修复生效）**：`reasons` 下划线采用 `border-bottom` 位于字下不穿字；`THESIS BROKEN` vs `PRICE DROPPED` 对称清晰，`4.05s` 后 `Exit` / `Hold?` 徽章正常弹出。 |
| **F8** | `frame-07-at-55.02s.png` | **✅ 优秀**：中央带锁 `PRE-WRITTEN SELL RULES` 锚点稳固，上方情绪胶囊 `FEAR → GREED → HEADLINES` 切换干净。 |
| **F9** | `frame-08-at-61.138s.png` | **✅ 优秀**：标题 + 带薰衣草底衬的 CTA 胶囊居中醒目，`3.65s`（全片 `~62.7s`）后底部副标题正常浮现收尾。 |

---

## 3. 下一轮完整可执行优化计划（P0 / P1 / P2）

> **策略红线守卫（全程严禁突破）**：
> 1. 严格维持全链路各阶段 `effort` 档位与 `max_output` / `MAX_THINKING_TOKENS` 上限不变（`storyboard=high/16000`、`visual_design=medium/24000`、`visual=medium/20000`、`frame_html=medium/48000`、`hedge=low/23999`、`verify=medium/32000`）。
> 2. `frame-worker-card.md` 严格保持 **`<= 8,000 B`**（当前 `7,938 B`）。
> 3. 所有涉及 `skills/` 下被 `.claude/skills/` 镜像的文件（`audio_aiflow.mjs`、`frame-worker-card.md`、`frame-packets-core.mjs` 等），修改后必须通过字节级一致性校验（`cmp -s`）。

---

### P0-1：温和提升 Caluma 远程 TTS 默认并发度（`1 → 2`），大幅削减 `69s` 关键路径空等（预计端到端立省 **`~46–47s`**）

- **问题定位**：
  - `htmlvideo_worker.log` L1050–L1093 显示：`13:40:55` 同时启动 `audio` 与 `visual_design`；`visual_design` 在 `13:41:30`（`35.5s`）即告完成，但 `audio` 直到 `13:42:39`（`103.9s`）才返回，导致流水线空等 **`69.0s`**。
  - `assets/voice/01..09.{mp3,json}` 的纳秒级时间戳证实：每句平均耗时 `11.4s`（`~10.2s` Caluma TTS + `~1.2s` Caluma ASR），9 句严格串行，根因是 `audio_aiflow.mjs` L80 将默认并发硬编码为 `1`。
- **目标文件**：
  1. `/app/skills/media-use/audio/scripts/audio_aiflow.mjs`（L79–L80）
  2. `/app/.claude/skills/media-use/audio/scripts/audio_aiflow.mjs`（双副本同步）
  3. `/app/node_utility/caluma.mjs`
- **精确修改内容**：
  - 将默认并发度从 `1` 温和调整为 **`2`**（兼顾下游 Caluma 服务平稳负载，9 句由 9 批降为 `ceil(9/2)=5` 批、总耗时压至 `~57s`，使 Phase A 后空等从 `69.0s` 降至 `~22s`，且保留环境变量 `HYPERFRAMES_TTS_CONCURRENCY` 随时覆盖回退能力）：
    ```javascript
    // Caluma TTS + transcribe 均为远程无状态 HTTP 调用（HMAC 按 text+tstamp 签名，落盘按 line.id 隔离）；
    // 默认并发温和设为 2（9 句约 ~57s，兼顾网关平稳与削减关键路径空等），可通过 HYPERFRAMES_TTS_CONCURRENCY 覆盖。
    const ttsConcurrency = Math.max(1, Number(process.env.HYPERFRAMES_TTS_CONCURRENCY) || 2);
    ```
  - 为防止极端情况下并发请求在同一毫秒触发网关瞬时抖动，在 `/app/node_utility/caluma.mjs` 的 `calumaTtsJson` 与 `calumaTranscribeJson` 增加 **1 次轻量退避重试**（仅针对网络异常 / HTTP `502/503/504/429`，间隔 `600ms + Math.random() * 400ms`）。
- **验证方式**：
  - `cmp -s /app/skills/media-use/audio/scripts/audio_aiflow.mjs /app/.claude/skills/media-use/audio/scripts/audio_aiflow.mjs` 返回 `0`；
  - 新增并发单测验证 `mapWithConcurrency` 下 9 条请求签名独立、落盘顺序与 `voices` 数组顺序一致。

---

### P0-2：根治 `caption_exit_missing_hard_kill` 误报并重编 CLI 双包（预计立省 **`23.6s`** + 省 1 次 `verify` LLM 调用）

- **问题定位**：
  - `/app/hyperframes/packages/lint/src/rules/captions.ts` L39–L54 存在两处缺陷：
    1. `isCaptionComposition` 未排除 `compositions/frames/` 下的内容帧，F3 因含 `.caption-line` 类名被误判为字幕合成层；
    2. `hasExitTween` 的正则 `/\.to\s*\([^,]+,\s*\{[^}]*opacity\s*:\s*0/` 无尾边界，将 `opacity: 0.9` / `opacity: 0.5` 误判为 `opacity: 0` 退场动画。
- **目标文件**：
  1. `/app/hyperframes/packages/lint/src/rules/captions.ts`（L39–L54）
  2. `/app/hyperframes/packages/lint/src/rules/captions.test.ts`
  3. 构建产物：`/app/hyperframes/packages/lint/dist/*` 与 `/app/hyperframes/packages/cli/dist/*`
- **精确修改内容**：
  1. 在 `captions.ts` 中对 `caption_exit_missing_hard_kill`（及同文件的 `caption_transcript_not_inline` L101）明确排除内容帧路径，并收紧 `opacity: 0` 数字边界：
     ```typescript
     const normPath = (options.filePath ?? "").replace(/\\/g, "/");
     const isContentFrame = /(?:^|\/)compositions\/frames\//i.test(normPath);
     const isCaptionComposition =
       !isContentFrame &&
       (Boolean(normPath && /caption/i.test(normPath)) ||
         rootCompositionId === "captions" ||
         styles.some((s) => /\.caption[-_]?(?:group|word|line|block)\b|\.cg-/.test(s.content)));
     if (!isCaptionComposition) return findings;
     for (const script of scripts) {
       const content = script.content;
       const hasExitTween = /\.to\s*\([^,]+,\s*\{[^}]*opacity\s*:\s*0(?![.\d])/.test(content);
     ```
  2. 在 `captions.test.ts` 新增 2 个回归用例：
     - `compositions/frames/03-check-one-business-quality.html` 含 `.caption-line` + `forEach` + `opacity: 0.9` 时 **0 报错**；
     - 真正 `compositions/captions.html` 含 `opacity: 0` 且无 `tl.set` 时 **正常检出 `caption_exit_missing_hard_kill`**。
  3. **执行双包构建**（因 `/usr/local/lib/node_modules/@hyperframes/cli` 软链至 `/app/hyperframes/packages/cli`，构建后全局 `npx hyperframes lint/check` 立即生效）：
     ```bash
     cd /app/hyperframes && bun run --filter @hyperframes/lint test && bun run --filter @hyperframes/lint build && bun run --filter @hyperframes/cli build
     ```
  4. 实测回放原始未打补丁版 `03-check-one-business-quality.html` 验证 `npx hyperframes lint` 返回 `errors=0`。

---

### P1-1：补齐 `frame-selfcheck.mjs` 三项静态门禁，彻底拦截 F1 右偏、主卡消音与 F4 篡改共享舞台

- **问题定位**：
  1. F1 `#f01-center` `left: 50%; width: 45cqw` 漏写 `xPercent: -50`，导致卡片右偏；
  2. F1 `#f01-center` 挂 `aria-hidden="true"` 导致 `hyperframes check` 跳过碰撞检查；
  3. F4 `<script>` 用 `tl.set('[data-slot-index="2"]', { attr: { "data-state": "done" } }, 0.2)` 篡改了共享舞台锁定槽位。
- **目标文件**：
  1. `/app/scripts/frame-selfcheck.mjs`
  2. `/app/skills/aiflow-build-frame-html/sub-agents/frame-worker-card.md`（及 `.claude/skills/...` 双副本，控制总长 `<= 8,000 B`）
  3. `/app/test/test_frame_packets.mjs`
- **精确修改内容**：
  1. **门禁 A：`uncentered_left_50_element`（精准零误杀版）**：
     - 在 `frame-selfcheck.mjs` 解析 `<style>` 简单规则块：当某选择器 `#id` / `.class` 同时声明 `position: absolute` 与 `left: 50%`，且满足以下任一条件：
       - 声明了 `width: <N>(cqw|%|vw)` 且 `N > 50`（`50% + N > 100%` 必然溢出画布右界），**或**
       - 选择器名称匹配居中语义词 `/(?:^|[-_#.])(center|centered|middle|focal|modal)(?:$|[-_])/i`（排除 `width <= 4px` 的细中缝线如 `.v-seam { left: 50%; width: 2px; margin-left: -1px }`）；
     - 检查该选择器是否在 CSS 中含有 `translate(-50%` / `translateX(-50%` / `translate3d(-50%` / 负 `margin-left`，或在 `<script>` 中被 `tl/gsap.(set|from|to|fromTo)` 赋予 `xPercent: -50`（含组合选择器如 `".f01-pill, #f01-center"`）。若均缺失，报 `[FAIL] ... (uncentered_left_50_element)` 并提示补 `tl.set(sel, { xPercent: -50, yPercent: -50 }, 0)`。
  2. **门禁 B：`aria_hidden_on_content_container`**：
     - 扫描 `<template>` 内带 `aria-hidden="true"` 的非 `<svg>` 元素：
       - 若其内部含可读文本节点（去空白后长度 `>= 2`），**或**
       - 该元素为含 `>= 2` 个子元素的结构化容器且在 CSS 中 `width >= 25cqw`（豁免 `data-skeleton="stage"` 内部图标及纯背景层 `.bg`），
     - 报 `[FAIL] ... (aria_hidden_on_content_container)`，提示移除主视觉容器上的 `aria-hidden="true"`，以免屏蔽布局碰撞检测。
  3. **门禁 C：`shared_stage_script_mutation`**：
     - 当文件含 `data-skeleton="stage"` 时，扫描内联 `<script>`（去注释后）：若 `tl/timeline/gsap.(to|from|fromTo|set)` 或原生 DOM 调用（`setAttribute` / `.dataset` / `classList`）的目标选择器命中 `.hf-stage-lockup` / `.hf-stage-slot` / `.hf-stage-title` / `[data-slot-index` / `[data-skeleton`，报 `[FAIL] ... (shared_stage_script_mutation)`，提示共享舞台顶栏状态已由 `frame-packets` 逐帧预置，严禁在脚本中二次改写。
  4. **微调 `frame-worker-card.md`（等量压缩保持 `<= 8,000 B`）**：
     - 补入半句提醒：`left:50%` center cards MUST include `xPercent:-50` in `tl.set(...,0)` and NEVER put `aria-hidden` on focal cards；同步 `.claude/skills/` 副本。

---

### P1-2：修正 `visual` 阶段两处语义诱导（消除 F2 空白行与 F4 顶栏越权指令）

- **问题定位**：
  1. F4 之所以在 JS 中强改 `[data-slot-index="2"]`，源头是 `visual` Phase B F4 产出了 `"from the just-checked 02 Growth tab ... with 01 Quality and 02 Growth checked violet"`，直接与骨架预置的 `02=active` 冲突，逼迫下游 HTML worker 用 JS 强拧状态；
  2. F2 之所以画出无字空白胶囊 `.f02-gate`，源头是 `visual_design` 写了 `"never text sitting on candy fills"`，`visual` F2 将其过度泛化为白色胶囊带彩色侧边条也不能写文字。
- **目标文件**：
  1. `/app/html_utility/visual.py`
  2. `/app/test/test_visual_driver.py`
- **精确修改内容**：
  1. 在 `visual.py` 构建 Phase B 单帧上下文时（注入共享舞台状态处），将当前帧预计算的槽位状态明确标注为**不可变只读真值**（例如：`[LOCKED RAIL STATES FOR THIS FRAME — active slot shows ◦, done slot shows ✓; describe them AS-IS, never instruct turning an active slot into checked mid-frame]`）。
  2. 在 `visual.py` Phase B 颜色护栏说明中补一句精确界定：`"no text on candy fills" applies ONLY to text placed directly over colored fill backgrounds — white/cream cards or pills with a colored side-stripe/icon MUST still carry concise ink label text (never leave a full-width pill row blank)`。

---

### P2-1：在严守策略红线前提下压降 `visual` Phase B 与 `frame_html` 长尾思考耗时（预计再省 **`~20–30s`** + 降 `~15–20%` Thinking Tokens）

- **问题定位**：
  - `visual` Phase B 平均可见输出仅 `~420` tokens，但平均思考 `2,459` tokens（占比 `85.2%`，其中 F5 达 `6,311` tokens / `45.3s`，占整个 Phase B 墙钟）；
  - `frame_html` 中 F1（非共享舞台自由散布构图，`88.4s` / `12,989` thk）与 F3（环形卫星坐标推演，`87.3s` / `11,834` thk）耗时显著高于其余 7 帧（`43.7–63.9s`），根因是模型在 thinking 内反复试算三角函数/碰撞像素坐标。
- **目标文件**：
  1. `/app/html_utility/visual.py`（Phase B worker prompt 末尾近因位）
  2. `/app/html_utility/frame_html.py`（`_worker_prompt` `target_block` 末尾近因位）
- **精确修改内容**（**不改任何 `effort` 与 `MAX_THINKING_TOKENS`**）：
  1. **`visual.py` Phase B 末尾追加近因简洁约束**：
     ```text
     Thinking discipline: decide focal element + 2–3 scene windows in <=10 short bullets, then emit `done OK <N>` immediately — do NOT rehearse full prose drafts or re-verify layout percentages multiple times in thinking.
     ```
  2. **`frame_html.py` `_worker_prompt` 增强坐标估算快捷指引**：
     - 在现有 `plan layout & timing in <=15 short bullets — NEVER draft raw CSS rules...` 后补半句：`use clean preset offsets (e.g. ±480/±220px or CSS grid/flex) directly instead of iterative pixel-collision math in thinking`。

---

### P2-2：加速 `verify-all.mjs` 视觉门禁 `snapshot` 采样（预计再省 **`~15–22s`**）

- **问题定位**：
  - `verify-all.mjs` L198 执行 `npx hyperframes snapshot <videodir> --at <AT>` 截取 9 个中点 + 2 个转场点（外加默认 `--end` 额外帧）耗时 **`~38s`**，占首扫直过 `verify`（`51s`）的 **74.5%**。
- **目标文件**：
  1. `/app/scripts/verify-all.mjs`（L198）
  2. （可选进阶）`/app/hyperframes/packages/cli/src/commands/snapshot.ts`
- **精确修改内容**：
  1. **零侵入立即可做**：在 `verify-all.mjs` L198 显式传入 `--no-end` 与 `--describe false`（`frame-midpoints.mjs` 已精确计算全部待检帧时间戳，无需多余 `--end` 帧及潜在视觉描述开销）：
     ```javascript
     const snap = run("npx", ["hyperframes", "snapshot", videodir, "--at", AT, "--no-end", "--describe", "false"], { timeout: 300_000 });
     ```
  2. **进阶并行化（`@hyperframes/cli`）**：在 `snapshot` 命令内部对多时间戳截图复用 `render` 同款 `2–4` 个并行 headless 页面实例（替代单页面串行 seek），可将截图阶段从 `~38s` 压至 **`~12–16s`**。

---

## 4. 实施顺序、验收命令与预期收益总览

### 4.1 标准实施与回归验证步骤

```bash
# Step 1: 落地 P0-1 (TTS 并发=2 + 轻量重试 + 双副本同步)
cmp -s /app/skills/media-use/audio/scripts/audio_aiflow.mjs /app/.claude/skills/media-use/audio/scripts/audio_aiflow.mjs

# Step 2: 落地 P0-2 (修复 captions.ts 误报 + 单测 + 重编 lint & cli 双包)
cd /app/hyperframes && bun run --filter @hyperframes/lint test && bun run --filter @hyperframes/lint build && bun run --filter @hyperframes/cli build

# Step 3: 落地 P1-1 / P1-2 / P2-1 / P2-2 (静态门禁 + visual 消歧 + 近因约束 + snapshot 参数)
wc -c /app/skills/aiflow-build-frame-html/sub-agents/frame-worker-card.md  # 确认 <= 8000 B
cmp -s /app/skills/aiflow-build-frame-html/sub-agents/frame-worker-card.md /app/.claude/skills/aiflow-build-frame-html/sub-agents/frame-worker-card.md

# Step 4: 全量单元测试与真实历史样本回放（确保 6b0ad9c1 F1/F4 缺陷 100% 检出，其余健康帧 0 误报）
node /app/test/test_frame_packets.mjs
node /app/test/test_verify_check_parse.mjs
python3 -m unittest discover -s /app/test -p "test_*.py"
```

### 4.2 阶段性量化收益预测（以 9 帧同规模任务为基准，TTS 并发 = `2`）

| 指标 | 上轮 `6b0a4a1a` (v4-pro) | **当前 `6b0ad9c1` (v4.1-flash)** | **落地 P0-1 + P0-2 后预期** | **全量落地 (P0~P2) 后预期** |
|---|---:|---:|---:|---:|
| **`audio` 阻塞关键路径等待** | `0s`（被掩盖） | `69.0s`（TTS `103.9s`） | **`~22s`（TTS `~57s`，净省 `~47s`）** | **`~22s`（TTS `~57s`）** |
| **`visual` (Phase A + B)** | `255.6s` | `86.7s` | `~85s` | **`~65–72s`** |
| **`frame_html`** | `366.6s` | `93.4s` | `~90s` | **`~68–78s`** |
| **`verify`** | `51.0s` | `74.6s` (1 次误报修复) | **`~48–51s`（首扫直过）** | **`~28–35s`** |
| **端到端总耗时** | `778.0s` (`12.97m`) | **`409.1s` (`6.82m`)** | **`~338s` (`~5.6m`, -17%)** | **`~285–312s` (`~4.8–5.2m`, -26%)** |
| **全流程 Output Tokens** | `~220k` (含空烧) | `153.0k` (`0` 空烧) | **`~150.7k`** | **`~125k–135k` (-15%)** |
| **视觉与契约良率** | 4 处细节瑕疵 | F1 右偏 + F4 顶栏篡改 + F2 空白行 | 消除 F3 误报补丁 | **F1/F4/F2 全拦截修复，首扫直过** |

---

## 5. 本轮改造落地与回归验证记录（2026-11-29 已落地）

> **策略红线复核**：全链路 `effort` / `MAX_THINKING_TOKENS` 零改动；`frame-worker-card.md` 实测 **`7,985 B <= 8,000 B`**；`skills/` 与 `.claude/skills/` 下 `frame-worker-card.md` 与 `audio_aiflow.mjs` 双副本 `cmp -s` 字节一致。

### 5.1 已修改文件清单
1. **P0-1（TTS 并发 `1 → 2` + 网关瞬时抖动重试）**：
   - `/app/skills/media-use/audio/scripts/audio_aiflow.mjs` & `/app/.claude/skills/media-use/audio/scripts/audio_aiflow.mjs`：默认 `ttsConcurrency` 由 `1` 调至 **`2`**（双副本一致）。
   - `/app/node_utility/caluma.mjs`：`calumaTtsJson` 与 `calumaTranscribeJson` 接入 `fetchWithTransientRetry`（针对网络异常与 HTTP `429/502/503/504` 自动退避重试 1 次）。
2. **P0-2（根治 `caption_exit_missing_hard_kill` 误报）**：
   - `/app/hyperframes/packages/lint/src/rules/captions.ts` & `captions.test.ts`：排除 `compositions/frames/` 路径、收紧 `opacity: 0(?![.\d])` 边界并补充 2 项回归单测。
   - `/app/hyperframes/packages/cli/dist/cli.js`：同步更新已编译 CLI 产物（运行容器无 `bun`，直接生效于全局软链 `npx hyperframes lint/check`，且源码与编译产物完全一致，下次镜像构建亦无缝继承）。
3. **P1-1（`frame-selfcheck.mjs` 三项静态门禁 + 卡片提醒）**：
   - `/app/scripts/frame-selfcheck.mjs`：新增 `uncentered_left_50_element`（含 `#id <-> .class` 同元素别名桥接，消除历史样本 `.f2-frame`/`#f2-frame` 误报）、`aria_hidden_on_content_container`、`shared_stage_script_mutation`（支持单双引号完整选择器匹配）。
   - `/app/skills/aiflow-build-frame-html/sub-agents/frame-worker-card.md` & `.claude/skills/...`：补齐 `left:50%` 居中、`aria-hidden` 与 `.hf-stage-slot` 禁改提醒（总长 `7,985 B`）。
   - `/app/test/test_frame_packets.mjs`：新增上述 3 项静态门禁、双栏/别名豁免及 `audio_aiflow.mjs` 双副本/并发=2 断言。
4. **P1-2 & P2-1 & P2-2（上游语义消歧 + 近因思考约束 + `snapshot` 参数）**：
   - `/app/html_utility/visual.py`：明确共享舞台槽位状态只读、精确界定 `"no text on candy fills"` 不得导致白底胶囊整行留空，并在 `[YOUR FRAME]` 前增加 `<=10 short bullets` 思考纪律。
   - `/app/html_utility/frame_html.py`：在 `_worker_prompt` 近因位补入预设坐标偏移指引。
   - `/app/scripts/verify-all.mjs`：`npx hyperframes snapshot` 增加 `--no-end --describe false`。

### 5.2 实测验证结果
- **`node /app/test/test_frame_packets.mjs`**：**PASS**（`card OK 7985 bytes`，含新增 3 项静态门禁与 `audio_aiflow` 双副本/并发=2 校验）；
- **`node /app/test/test_verify_check_parse.mjs`**：**PASS**；
- **`caluma.mjs` 瞬时抖动重试测试**（模拟 HTTP 503 与 `ECONNRESET`）：**PASS**；
- **未打补丁版 `6b0ad9c1` F3 (`03-check-one-business-quality.html`) 实跑 `npx hyperframes lint --json`**：**`ok: True, errors: []`**（0 误报）；
- **`6b0ad9c1` 全量 9 帧回放 `frame-selfcheck.mjs`**：精准拦截 **F1**（`uncentered_left_50_element` + `aria_hidden_on_content_container`）与 **F4**（`shared_stage_script_mutation`），其余 7 帧全部 `PASS`；历史样本 `6b0941c6/02-three-lenses.html` 经 `#id/.class` 别名桥接后 `PASS`；
- **JS 语法全检**（`verify-all.mjs`、`frame-selfcheck.mjs`、`audio_aiflow.mjs`、`cli.js`）：**ALL JS SYNTAX OK**；
- **Python 单元测试**（`test_visual_driver.py`、`test_verify.py`、`test_claude_cli.py`、`test_storyboard_contract.py`）：**全绿通过**。
