# `video_intent` 与 `video_create` 容器拆分全量审计与架构设计方案

> **审计对象**：`cm-worker/video/htmlvideo-worker` 全链路代码、镜像构建、容器编排、挂载卷、环境变量、上下游协议与回归测试集  
> **目标**：将 `task_video_intent`（意图识别）与 `task_video_create`（视频生成）彻底拆分为**两个独立镜像与独立容器服务**，消除单容器混部阻塞与副作用，支持**同机独立启停发版**及后续**异机（纯 CPU 节点 vs GPU 节点）分别独立部署**  
> **审计日期**：2026-12-21

---

## 1. 核心审计结论（Executive Summary）

通过对当前仓库源码、Dockerfile、Compose 编排及生产运行案例日志的逐文件交叉审计，结论如下：

1. **混部现状存在严重队头阻塞与资源错配**：
   - 当前单容器启动单一 Celery 进程同时监听两条队列（`-Q us_videointent_queue,us_videocreate_queue --concurrency=1`）。
   - `video_create` 单任务耗时 **5～15+ 分钟**（重 GPU 渲染 + 多阶段 LLM fan-out + 跨区大文件同步），而 `video_intent` 是前端强交互前置步骤，单任务仅需 **3.8～7.5 秒**（纯文本解析 + 单轮免工具 LLM 请求）。混部且 `concurrency=1` 导致一旦有视频生成任务在跑，后续用户的意图识别请求会被迫排队数分钟；但若盲目调高混部容器并发度，又会导致多个 16-worker Chromium + NVENC 渲染任务并发争抢显存与内存引发 OOM。
2. **上下游协议天然解耦，拆分对上游零侵入**：
   - RabbitMQ 队列（`us_videointent_queue` / `us_videocreate_queue`）与 Celery Task 名（`task_video_intent` / `task_video_create`）**原本即已分离**，上游 Producer（`uscm`）与 `UserServer`（`/inapi/updatetask`）**无需任何代码或路由改动**。
3. **两任务之间零共享 `/app/videos` 文件系统依赖，天然支持异机部署**：
   - 审计 `build_assets/htmlvideo_task.py:166-197` 与 `216-243` 确认：`video_intent` 虽然在本地 `/app/videos/{today}/user{uid}/..._intent.json` 写了一份归档文件，但**完整结果（含提取后的原文 `content`）已通过 `update_task_status(..., generate_content=intent_json)` 全量回传 UserServer**。
   - `video_create` 执行时所需全部字段（`content`、`message`、`angle`、`arc`、`audience`、`name`、`summary`、`customization`、`notes`）均由上游通过 Celery `payload` 直接传入；`intent_taskid` 仅在 L242 打印日志追踪，**从不读取 `video_intent` 落盘的 `intent.json`**。
4. **代码层存在 6 处必须剥离的隐式耦合与副作用**：
   - `htmlvideo_task.py` 模块顶层强耦合了 `import torch` / `get_device()` / `@cuda_error_handler`、启动期无条件执行 `initialize_file_delivery()`（预热 SSH ControlMaster 与后台文件投递线程）、硬编码共用 `/app/log/htmlvideo_worker.log` 日志轮转文件、共用容器 `hostname`、混挂宿主机卷，以及 2 份回归单测硬编码读取 `/app/htmlvideo_task.py`。

---

## 2. 现状架构与全量耦合点审计

### 2.1 资源画像与运行特征对比审计

| 审计维度 | `video_intent`（意图识别） | `video_create`（视频渲染生成） | 审计评估 |
| :--- | :--- | :--- | :--- |
| **RabbitMQ 队列** | `us_videointent_queue` | `us_videocreate_queue` | 已分离，无需改上游 |
| **Celery Task 名** | `task_video_intent` | `task_video_create` | 已分离，保持原名即可 |
| **典型单次耗时** | **3.8s ～ 7.5s** | **300s ～ 900s+** | 相差约 2 个数量级 |
| **计算资源特征** | **纯 CPU + 网络 I/O**（单次 HTTP/CLI 等 LLM 响应） | **重 GPU + 多核 CPU + 大内存 + 磁盘/网络 I/O** | 必须分离计算池 |
| **推荐单容器并发** | `--pool=threads --concurrency=4`（可按需扩至 4～8） | `--pool=threads --concurrency=1`（内部已含并行线程池与 16 渲染 worker） | 独立控制并发与预取 |
| **GPU 硬件依赖** | **0（完全不需要 NVIDIA 驱动或 GPU）** | **强依赖**（`npx hyperframes render --gpu --browser-gpu`：WebGL `beginFrame` 帧采集 + FFmpeg NVENC 编码） | `intent` 可部署在任意纯 CPU 廉价节点 |
| **结果交付方式** | HTTP `POST /inapi/updatetask` 的 `generate_content` 字段直接回传 JSON 字符串 | 异步 `file_delivery` 队列通过 **QUIC / rsync(socat SSH) / 局域网 HTTP** 投递 MP4 成片后再回传 `uri` | `intent` 完全不需要 `file_delivery` 与 SSH/QUIC 基础设施 |
| **Claude CLI 模式** | `skill="intent"`：`--tools ""`（零工具纯文本输出）+ `--disable-slash-commands` + 禁 Hooks，**不读任何 `/app/.claude/skills`** | 多阶段调用 `storyboard` / `visual_design` / `visual` / `frame_html` / `repair` / `verify`，**强依赖 `/app/.claude/skills/*` 与 Node/Bun 脚本** | `intent` 容器无需打包庞大的 skills 与 HyperFrames 渲染栈 |

---

### 2.2 代码级耦合与副作用逐项审计

#### 耦合点 A：`htmlvideo_task.py` 顶层 PyTorch/CUDA 强绑定（P0）
- **现状证据**：
  - `build_assets/htmlvideo_task.py:11` 顶层 `import torch`；
  - `L43` 导入 `from utility.gpu_util import cuda_error_handler`（`gpu_util.py:1` 同样顶层 `import torch`）；
  - `L104-106` 模块导入期即执行 `is_half = ishalf(); device = get_device(); dtype = get_dtype()`（`config/settings.py:2` 顶层 `import torch` 并校验 `GPU_INDEX`）；
  - `L115` 在 `video_intent` 上挂载了 `@cuda_error_handler(logger)`。
- **深度审计发现**：
  - 全仓检索 `torch` 确认，`htmlvideo-worker` **整个仓库没有任何本地 PyTorch 模型推理逻辑**（`celery_worker.py:15` 的 `"indextts_worker"` 与 `htmlvideo_task.py:80` 的 `indextts_model = None` 均为早期从 TTS Worker 模板迁移时的历史残留；`video_create` 实际使用 GPU 的唯一路径是 `html_utility/render.py:14-62` 子进程调用 `nvidia-smi -L` 与 `npx hyperframes render --gpu --browser-gpu`）。
- **风险影响**：
  - 若不剥离 `torch` 顶层导入，`videointent-worker` 被迫捆绑数 GB 的 PyTorch + CUDA 镜像层；且在无 GPU 主机或 `GPU_INDEX` 配置不匹配时存在启动期报错隐患。
- **拆分治理**：
  - 独立后的 `videointent_task.py` **彻底移除 `torch`、`config.settings.get_device` 与 `cuda_error_handler` 依赖**，做到纯标准库 + `celery` + `requests` + `claude` CLI 即可运行。

#### 耦合点 B：模块导入期无条件初始化 `initialize_file_delivery()`（P0）
- **现状证据**：
  - `build_assets/htmlvideo_task.py:470` 在模块顶层无条件调用 `initialize_file_delivery()`：
    1. 读取 `/app/data/socat_rsync_proxies` 并调用 `initialize_ssh_connections_for_proxies` 预热所有跨区 SSH ControlMaster 连接（在 `/app/data/ssh_control` 生成 socket）；
    2. 检查 `QUIC_CLIENT_HOST` / `QUIC_CLIENT_PORT`（未配置时直接打 `ERROR: init_quic_missing_endpoint`）；
    3. 启动 `SYNC_SLOT_COUNT = 2` 个 `file-delivery-slot-*` 后台守护线程。
- **风险影响**：
  - `video_intent` 从不投递媒体文件；若保留该逻辑：
    - 同机双容器若共用 `/home/aigc/data/ssh_control/htmlvideo-worker`，两个容器同时建立/覆写 ControlMaster socket 会发生连接争用；
    - 异机独立部署 `videointent-worker` 时，会被迫要求挂载 `.ssh` 私钥、`socat_rsync_proxies` 及配置 QUIC 环境变量。
- **拆分治理**：
  - `videointent_task.py` **不导入、不调用** `file_delivery` / `socat_rsyc_util` / `quic_http_transport`；仅 `videocreate_task.py` 保留文件投递初始化。

#### 耦合点 C：跨容器数据边界——`/uploads/...` 上传文件读取链路审计（P0，异机部署关键项）
- **现状证据**：
  - `build_assets/htmlvideo_task.py:139-156`：当 `source == 'upload'` 且 `payload['content']` 为空时，`video_intent` 调用 `html_utility/intent.py:load_upload_content(uri)`（支援 `.txt`/`.md`/`.docx`/`.pdf` 等，上限 10MB / 截断 10,000 字符）。
  - `build_assets/html_utility/intent.py:85-128`（`_read_upload_raw_bytes`）采用二级读取机制：
    1. **优先本地盘**：检查 `HTMLVIDEO_UPLOADS_DIR`（默认 `/app/data/uploads`，宿主机挂载 `/home/aigc/data/userupload/aivoicelab`）；
    2. **自动 HTTP 回退**：本地未命中且配置了 `LOCAL_NGINX_HOST` 时，自动拼接 `http://{LOCAL_NGINX_HOST}{uri_clean}`（支持带 `http://` 或 `https://` 前缀）拉取字节流。
  - 提取出的纯文本随后写入 `intent['content'] = content` 回传上游；后续 `video_create` 直接从 Celery `payload['content']` 拿纯文本，**完全不访问 `/app/data/uploads`**。
- **异机独立部署审计要求**：
  - **同机部署期**：仅需给 `videointent-worker` 只读挂载 `/home/aigc/data/userupload/aivoicelab:/app/data/uploads:ro`（`videocreate-worker` 可直接移除该挂载）。
  - **异机独立部署期**：当 `videointent-worker` 部署到非上传落盘节点时，必须确保 `LOCAL_NGINX_HOST` 配置为该节点网络可达的 Nginx 地址（跨机房部署时建议配置内部网关或 HTTPS 域名，并建议将 `intent.py:121` 的 `urlopen` 超时由硬编码 `10s` 改为支持环境变量 `HTMLVIDEO_UPLOAD_FETCH_TIMEOUT=15` 可调；同时镜像内确保预装 `pypdf` 或 `poppler-utils` 的 `pdftotext`，保证 `.pdf` 上传解析在瘦身镜像中可用）。

#### 耦合点 D：日志文件、Claude 会话目录与 Celery 节点名冲突（P1）
- **现状证据**：
  1. `htmlvideo_task.py:70-75` 硬编码 `log_file="/app/log/htmlvideo_worker.log"`，使用 `TimedRotatingFileHandler(when='midnight')`；
  2. `docker-compose.yml:5-6,35-38` 容器 `hostname: htmlvideo-worker`，且使用 `network_mode: host`；若两容器不区分 `hostname` 或 Celery `-n` 节点名，连接同一 RabbitMQ 时会触发 `celery@<host>` pidbox 广播节点重名冲突；
  3. `claude_cli.py` 默认将调试请求抓包写入 `/app/log/api-bodies`（启动期及运行期执行 `cleanup_api_bodies()` 按容量/天数清理），Claude CLI 会话转录写入 `/app/log/claude/projects/...`。
- **拆分治理**：
  - **日志物理隔离**：
    - `videointent-worker` 宿主机挂载 `/home/aigc/data/aioutput/worker-logs/videointent-worker-logs:/app/log`，日志文件命名为 `/app/log/videointent_worker.log`；
    - `videocreate-worker` 宿主机挂载 `/home/aigc/data/aioutput/worker-logs/videocreate-worker-logs:/app/log`，日志文件命名为 `/app/log/videocreate_worker.log`。
  - **Celery 节点名与预取隔离**：
    - `celery_worker.py` 将历史遗留的 `Celery("indextts_worker", ...)` 规范化为 `Celery("htmlvideo_worker", ...)`（Celery App 名仅作本地命名空间，不影响基于 `name='task_video_*'` 和 `task_routes` 的消息协议）；
    - 启动命令显式加 `-n videointent@%h` 与 `-n videocreate@%h`，并加 `--prefetch-multiplier=1`（防止单个长耗时任务或慢请求在 worker 本地预取堆积，保障多副本水平扩展时的公平分发）。

#### 耦合点 E：Python 模块依赖边界审计（全量梳理）

```mermaid
flowchart TD
    subgraph Shared["公共共享层 (两容器共用)"]
        CW["celery_worker.py<br/>(RabbitMQ Broker & task_routes)"]
        CC["cmwk_common/*<br/>(log / util / module_enum / internal_auth / userserver_worker)"]
        CLI["html_utility/claude_cli.py<br/>+ claude_inspect_full.js"]
    end

    subgraph IntentOnly["videointent-worker 专属层 (纯 CPU / 零 GPU)"]
        IT["videointent_task.py<br/>(task_video_intent)"]
        IM["html_utility/intent.py<br/>(identify_intent + load_upload_content)"]
        IT --> CW
        IT --> CC
        IT --> IM
        IM --> CLI
    end

    subgraph CreateOnly["videocreate-worker 专属层 (GPU + HyperFrames + 跨区投递)"]
        CT["videocreate_task.py<br/>(task_video_create)"]
        CP["html_utility/create_pipeline.py"]
        ST["html_utility/{init_htmlvideo,storyboard,storyboard_contract,<br/>audio,visual,frame_html,verify,verify_overlap_autofix,<br/>render,fonts,video_constant}.py"]
        UT["utility/{file_delivery,quic_http_transport,<br/>samearea_http_transport,socat_rsyc_util,gpu_util,fasttext_lang}.py<br/>+ config/settings.py"]
        ND["scripts/*.mjs + node_utility/*<br/>+ skills/* (/app/.claude/skills)"]
        CT --> CW
        CT --> CC
        CT --> CP
        CT --> UT
        CP --> ST
        ST --> CLI
        ST --> ND
    end
```

- **模块依赖审计核对表**：
  - `html_utility/intent.py` 仅导入标准库与 `from html_utility.claude_cli import run_claude_result`；
  - `html_utility/claude_cli.py` **仅导入 Python 标准库**（`glob, json, logging, os, re, shutil, signal, subprocess, threading, time, uuid`），无任何第三方重依赖！
  - `build_assets/html_utility/__init__.py` 当前不存在（隐式命名空间包），无顶层连带导入副作用！因此 `from html_utility.intent import ...` **完全不会触发** `create_pipeline.py`、`render.py`、`frame_html.py` 等重型模块的导入。

#### 耦合点 F：既有回归测试集硬编码审计（P2）
- 检索 `build_assets/test/` 发现 2 个回归测试直接 `open("/app/htmlvideo_task.py")` 对 `video_create` 代码做静态文本断言：
  1. `build_assets/test/test_6b0fc5df_p0p1p2.py:19`：断言 `step_init(...)` 传入 `voice=` / `modelcat` / `modelname`；
  2. `build_assets/test/test_2026_12_16_optimizations.py:397`：断言 `video_create` 启动日志字段空格及未直接调用冗余 `step_sync_duration(`。
- **兼容策略**：拆分出 `videointent_task.py` 与 `videocreate_task.py` 的同时，同步更新这两处测试的目标文件路径为 `/app/videocreate_task.py`（并补充 `test_container_split.py` 静态与导入隔离单测）。

---

## 3. 目标容器化拆分架构设计

### 3.1 总体部署拓扑图（支持同机与异机独立部署）

```mermaid
flowchart LR
    USCM["上游 Producer (uscm)"]
    MQ[("RabbitMQ<br/>us_videointent_queue<br/>us_videocreate_queue")]
    USSV["UserServer<br/>/inapi/updatetask"]
    NGINX["Upload Nginx<br/>(LOCAL_NGINX_HOST / 本地卷)"]
    LLM["Anthropic / Qianfan<br/>LLM Gateway"]
    TTS["Caluma TTS / Transcribe"]
    SYNC["远端存储节点<br/>(QUIC / rsync / LAN HTTP)"]

    USCM -->|publish task_video_intent| MQ
    USCM -->|publish task_video_create| MQ

    subgraph HostA["节点 A：CPU 轻量主机（或同机独立容器）"]
        C_INTENT["容器 1: videointent-worker<br/>image: videointent-worker-image:0.1<br/>queue: us_videointent_queue<br/>concurrency: 4 (CPU only)"]
    end

    subgraph HostB["节点 B：GPU 渲染主机（或同机独立容器）"]
        C_CREATE["容器 2: videocreate-worker<br/>image: videocreate-worker-image:0.1<br/>queue: us_videocreate_queue<br/>concurrency: 1 (NVIDIA GPU)"]
    end

    MQ -->|consume| C_INTENT
    MQ -->|consume| C_CREATE

    C_INTENT -->|读取上传文档| NGINX
    C_INTENT -->|1-turn 无工具推理| LLM
    C_INTENT -->|COMPLETE + generate_content| USSV

    C_CREATE -->|多阶段推理 & fan-out| LLM
    C_CREATE -->|配音 & 词级时间戳| TTS
    C_CREATE -->|投递 MP4 成片| SYNC
    C_CREATE -->|过程态 & COMPLETE(uri)/FAILED| USSV
```

### 3.2 为什么必须采用「双独立 Compose + 双镜像」而非「单 Compose 双 Service」？

1. **彻底消除启停连带影响**：原 `stop_htmlvideo-worker.sh` 执行 `docker compose -f docker-compose.yml down --remove-orphans`。若两个服务写在同一个 `docker-compose.yml` 中，运维执行 `down` 或重部署 `create` 时会连带停掉 `intent`，反之亦然。使用独立的 `docker-compose.intent.yml`（固定 `name: videointent`）与 `docker-compose.create.yml`（固定 `name: videocreate`），两者生命周期 100% 隔离。
2. **异机无 GPU 环境直接起服**：若在同一个 `docker-compose.yml` 中包含带 `deploy.resources.reservations.devices: [driver: nvidia]` 的 service，在未安装 `nvidia-container-toolkit` 的纯 CPU 主机上部分 Compose 版本校验或误启动全量服务会直接报错。独立 `docker-compose.intent.yml` **零 GPU 声明、零 SSH 密钥挂载**，拷到任意纯 CPU 机器即可直接 `up -d`。
3. **单一源码仓防漂移（Monorepo, Multi-Image）**：**不建议**把仓库物理拆成两个 Git 目录——因为 `videointent` 与 `videocreate` 共用 `cmwk_common/*`、`celery_worker.py` 以及高频迭代的 `html_utility/claude_cli.py`。同仓维护、按两个 Dockerfile 分别构建各自所需的最小文件集，既保证 `claude_cli.py` 单一真源不漂移，又实现运行态与部署态完全解耦。

---

## 4. 详细拆分实施方案（文件级规格）

### 4.1 最终平级目录结构（已落地）

为方便未来两项服务完全按独立目录分发与异机部署，最终落地为与 `htmlvideo-worker` 平级的两个独立服务目录（原 `htmlvideo-worker` 保留用于灰度期快速回滚）：

```text
cm-worker/video/
├── htmlvideo-worker/                 # [保留] 旧混部目录（灰度期回滚兜底）
├── videointent-worker/               # [独立服务] 意图识别轻量容器（基于 python-image:0.4，纯 CPU）
│   ├── Dockerfile
│   ├── docker-compose.yml            # project name: videointent（零 GPU / 零 SSH）
│   ├── build-videointent-image.sh    # 同步 ../../common/sync_cmwk_common.sh 并构建 videointent-worker-image:0.1
│   ├── init_videointent-worker.sh
│   ├── start_videointent-worker.sh
│   ├── stop_videointent-worker.sh
│   ├── stepin_videointent-worker.sh
│   ├── conf/
│   │   └── env_videointent_example
│   └── build_assets/
│       ├── celery_worker.py          # 仅路由 task_video_intent -> us_videointent_queue
│       ├── videointent_task.py       # 零 torch / 零 file_delivery，独立 task_id 子目录
│       ├── start_videointent-task.sh # 只消费 us_videointent_queue，默认 concurrency=4
│       ├── cmwk_common/
│       ├── html_utility/{intent.py, claude_cli.py, claude_inspect_full.js}
│       └── test/test_videointent_worker.py
└── videocreate-worker/               # [独立服务] 视频生成渲染容器（基于 htmlframes-image:0.1，GPU）
    ├── Dockerfile
    ├── docker-compose.yml            # project name: videocreate（NVIDIA GPU / QUIC / socat）
    ├── build-videocreate-image.sh    # 同步 ../../common/sync_cmwk_common.sh 并构建 videocreate-worker-image:0.1
    ├── init_videocreate-worker.sh
    ├── start_videocreate-worker.sh
    ├── stop_videocreate-worker.sh
    ├── stepin_videocreate-worker.sh
    ├── conf/
    │   ├── agy_settings.json
    │   └── env_videocreate_example
    └── build_assets/
        ├── celery_worker.py          # 仅路由 task_video_create -> us_videocreate_queue
        ├── videocreate_task.py       # 含 file_delivery / GPU 渲染与动态积分结算
        ├── start_videocreate-task.sh # SSH 初始化 + 只消费 us_videocreate_queue，默认 concurrency=1
        ├── cmwk_common/
        ├── config/
        ├── html_utility/             # 完整生成与校验模块（已剥离 intent.py）
        ├── node_utility/
        ├── scripts/
        ├── skills/                   # 完整生成与渲染 skills（已剥离 aiflow-identify-intent）
        ├── stat/
        ├── utility/
        └── test/                     # 全量回归单测 + test_videocreate_worker.py
```

> **共享组件同步提醒**：两目录均继续通过 `../../common/sync_cmwk_common.sh` 自动同步 `cmwk_common`；后续若迭代 `html_utility/claude_cli.py`（尤其是 `intent` profile 或公共 CLI 逻辑），请注意双边同步。

---

### 4.2 任务入口与启动脚本设计规格

#### 1) `build_assets/videointent_task.py`（核心要点）
- **日志独立**：`log_file = os.getenv("VIDEOINTENT_LOG_FILE", "/app/log/videointent_worker.log")`，`logger_name = "videointent_worker"`。
- **零重依赖导入**：仅导入 `celery_app`、`cmwk_common.{log, util, credits_policy, module_enum, userserver_worker}`、`html_utility.intent`、`html_utility.claude_cli.cleanup_api_bodies`。**不导入** `torch`、`utility.gpu_util`、`utility.file_delivery`、`utility.socat_rsyc_util`、`html_utility.create_pipeline`。
- **仅注册单一任务**：`@celery_app.task(name='task_video_intent') def video_intent(payload): ...`（业务逻辑、入参校验、`INTENT_MOCK`、`update_task_status` 返回结构与现有一字不差，100% 保持契约兼容）。
- **启动期动作**：仅执行一次非阻塞 `cleanup_api_bodies(logger=logger)`。

#### 2) `build_assets/start_videointent-task.sh`
```sh
#!/bin/sh
set -e
export PATH="$HOME/.local/bin:$PATH"

exec env PYTHONPATH=/app celery -A videointent_task worker \
  -Q us_videointent_queue \
  -n "videointent@${HOSTNAME:-$(hostname)}" \
  --pool=threads \
  --concurrency="${CELERY_CONCURRENCY:-4}" \
  --prefetch-multiplier="${CELERY_PREFETCH_MULTIPLIER:-1}" \
  --loglevel="${CELERY_LOGLEVEL:-info}"
```

#### 3) `build_assets/videocreate_task.py`（核心要点）
- **日志独立**：`log_file = os.getenv("VIDEOCREATE_LOG_FILE", "/app/log/videocreate_worker.log")`，`logger_name = "videocreate_worker"`。
- **仅注册单一任务**：`@celery_app.task(name='task_video_create') def video_create(payload): ...`。
- **保留全部渲染与投递能力**：保留 `initialize_file_delivery()`（socat SSH 预热 + QUIC/HTTP/rsync 异步投递队列）、`cleanup_api_bodies()`、分段进度上报与积分动态结算 `resolve_video_settle_credits`。
- **附带加固建议**：把 `import torch` 改为可选导入（`try: import torch except ImportError: torch = None`），使 `_cleanup_gpu_cache` 在无本地 PyTorch 时安全跳过，彻底解绑 Python `torch` 包与外部 `hyperframes --gpu` 渲染之间的虚假耦合。

#### 4) `build_assets/start_videocreate-task.sh`
```sh
#!/bin/sh
set -e

if [ -d /mnt/ssh-keys ]; then
  RUNTIME_HOME="${HOME:-$(getent passwd "$(id -u)" | cut -d: -f6)}"
  if [ -n "$RUNTIME_HOME" ]; then
    mkdir -p "$RUNTIME_HOME"
    ln -snf /mnt/ssh-keys "$RUNTIME_HOME/.ssh"
  fi
fi

if [ -d "$HOME/.ssh" ]; then
  chmod 700 "$HOME/.ssh"
  [ -f "$HOME/.ssh/id_rsa" ] && chmod 600 "$HOME/.ssh/id_rsa"
  [ -f "$HOME/.ssh/known_hosts" ] && chmod 644 "$HOME/.ssh/known_hosts"
fi

export PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True
export PRODUCER_PAGE_NAVIGATION_TIMEOUT_MS="${PRODUCER_PAGE_NAVIGATION_TIMEOUT_MS:-60000}"
export PATH="$HOME/.local/bin:$PATH"

exec env PYTHONPATH=/app celery -A videocreate_task worker \
  -Q us_videocreate_queue \
  -n "videocreate@${HOSTNAME:-$(hostname)}" \
  --pool=threads \
  --concurrency="${CELERY_CONCURRENCY:-1}" \
  --prefetch-multiplier=1 \
  --loglevel="${CELERY_LOGLEVEL:-info}"
```

---

### 4.3 双镜像构建方案（`Dockerfile.intent` 基于 `python-image:0.4` vs `Dockerfile.create` 基于 `htmlframes-image:0.1`）

#### 1) `python-image:0.4` 底座专项审计（`/home/aigc/work/aiservice/aivoice_service/aiflow-images/base-images/python-image`）

对 `base-images/python-image` 源码（`Dockerfile`、`python-image-version.env`、`build_assets/requirements.txt`、`build_assets/docker-entrypoint.sh`）与现网 `htmlframes-image:0.1` 镜像层（`19.0 GB`）进行逐层比对审计，结果如下：

| 审计项 | `python-image:0.4` 现状 | `videointent-worker` 需求 | 差异处置结论 |
| :--- | :--- | :--- | :--- |
| **系统与体积** | `python:3.11.9-slim`（Debian slim），约 **653 MB**；支持 `BUILD_REGION=cn/intl` 双源构建 | 纯 CPU 轻量运行，便于异机快速拉取部署 | 相比原 `19.9 GB` 混部镜像，**体积缩减约 95%（最终约 1.0 GB）** |
| **Python 核心库** | **已预装** `celery==5.5.1`、`requests==2.31.0`、`httpx==0.28.1`、`PyYAML==6.0.2`、`cryptography==45.0.2` | `celery_worker.py` + `cmwk_common/*` + `videointent_task.py` + `.pdf` 解析 | 核心通信库**全部已满足**；仅需增量 `pip install pypdf` 支撑 PDF 上传文本提取 |
| **系统工具包** | 已装 `git`、`gosu`、`openssh-client`、`rsync`、`tzdata` 等；**未装** `curl`、`xz-utils`、`poppler-utils` | 安装 Node/Claude 需 `curl`/`xz-utils`；PDF 二级兜底提取需 `pdftotext`（`poppler-utils`） | 在 `Dockerfile.intent` 中 `apt-get install -y --no-install-recommends curl ca-certificates xz-utils poppler-utils` |
| **Claude Code CLI** | **未预装** Node.js 与 `claude` CLI | `intent.py` 通过 `claude_cli.py` 调用 `claude --print` | 增量安装与 `htmlframes-image:0.1` 同版本的 `NODE_VERSION=24.21.0` + `@anthropic-ai/claude-code@2.1.266`（支持 `BUILD_REGION=cn/intl` 镜像源切换） |
| **Claude 关键 ENV** | 未预设 Claude 环境变量 | `claude_cli.py` 依赖 `CLAUDE_CONFIG_DIR=/app/log/claude`、`OTEL_LOG_RAW_API_BODIES=file:/app/log/api-bodies`、`IS_SANDBOX=1`（确保 `--dangerously-skip-permissions` 永不阻断） | 从 `htmlframes-image:0.1` 精确对齐注入上述 ENV（不默认开启 `ANTHROPIC_LOG=debug`，由 `HTMLVIDEO_CLAUDE_DEBUG_REQUEST` 按需控制） |
| **ENTRYPOINT 与用户权限（关键差异！）** | 预设 `ENTRYPOINT ["/usr/local/bin/docker-entrypoint.sh"]`：容器启动时自动将 `aigc` 用户对齐至 `AIGC_UID:AIGC_GID`（默认 `1001:1001`），`chown` `/app/log` 与 `/app/data`，最后 **`exec gosu aigc:aigc "$@"` 降权运行**（且底座 `/app` 内残留构建期 `requirements.txt`） | Celery 与 `claude` 子进程以 `aigc(1001:1001)` 运行，读写 `/app/log/claude`、`/app/log/api-bodies` 与 `/app/videos` | 1. 构建期先 `rm -rf /app/*` 清理底座残留（与 `translate-api-image` 规范一致）；<br>2. 预建目录并 `chown -R aigc:aigc /app`；<br>3. `init_videointent-worker.sh` 将宿主机挂载目录设为 `aigc:aigc`，避免 root 权限污染宿主机日志与归档文件！ |
| **本机基础镜像前置检查** | 宿主机当前已有 `python-gn-image:0.4`，尚未打 `python-image:0.4` 标签 | `Dockerfile.intent` 默认 `FROM python-image:0.4` | `build-videointent-image.sh` 增加前置检查：若本地无 `python-image:0.4`，自动提示或调用 `aiflow-images/base-images/python-image/build-python-image-cn.sh`（国际节点用 `build-python-image.sh`）先构建底座 |

#### 2) `Dockerfile.intent` 完整设计规格（产出 `videointent-worker-image:0.1`）

```dockerfile
ARG BASE_IMAGE=python-image:0.4
FROM ${BASE_IMAGE}

ARG BUILD_REGION=cn
ARG NODE_VERSION=24.21.0
ARG CLAUDE_CODE_VERSION=2.1.266

USER root

# 1. 安装轻量系统依赖（curl/xz 用于安装 Node+Claude；poppler-utils 提供 pdftotext 兜底 PDF 解析）
RUN if [ "$BUILD_REGION" = "cn" ] && [ -f /etc/apt/sources.list.d/debian.sources ]; then \
      sed -i 's|deb.debian.org|mirrors.tuna.tsinghua.edu.cn|g; s|security.debian.org|mirrors.tuna.tsinghua.edu.cn|g' /etc/apt/sources.list.d/debian.sources; \
    fi \
    && apt-get update \
    && apt-get install -y --no-install-recommends curl ca-certificates xz-utils poppler-utils \
    && rm -rf /var/lib/apt/lists/*

# 2. 安装 Node.js 与固定版本 Claude Code CLI（与 htmlframes-image:0.1 保持版本一致）
RUN set -eux; \
    ARCH="$(uname -m)"; \
    case "${ARCH}" in \
      x86_64|amd64) NODE_ARCH="x64" ;; \
      aarch64|arm64) NODE_ARCH="arm64" ;; \
      *) echo "unsupported arch: ${ARCH}" >&2; exit 1 ;; \
    esac; \
    if [ "$BUILD_REGION" = "cn" ]; then \
      NODE_BASE_URL="https://npmmirror.com/mirrors/node"; \
      NPM_REGISTRY="https://registry.npmmirror.com"; \
    else \
      NODE_BASE_URL="https://nodejs.org/dist"; \
      NPM_REGISTRY="https://registry.npmjs.org"; \
    fi; \
    curl -fsSL "${NODE_BASE_URL}/v${NODE_VERSION}/node-v${NODE_VERSION}-linux-${NODE_ARCH}.tar.xz" \
      | tar -xJf - -C /usr/local --strip-components=1; \
    npm install -g --registry="${NPM_REGISTRY}" "@anthropic-ai/claude-code@${CLAUDE_CODE_VERSION}"; \
    npm cache clean --force; \
    node --version && claude --version

# 3. 补充 PDF 纯 Python 提取依赖（celery/requests/httpx 已由 python-image:0.4 预装）
RUN if [ "$BUILD_REGION" = "cn" ]; then \
      python3 -m pip install --no-cache-dir pypdf -i https://pypi.tuna.tsinghua.edu.cn/simple; \
    else \
      python3 -m pip install --no-cache-dir pypdf; \
    fi

# 4. 清理 python-image 底座 /app 残留，仅拷入 intent 最小白名单文件（零 skills / 零渲染脚本）
RUN rm -rf /app/* \
    && mkdir -p /app/cmwk_common /app/html_utility /app/log /app/log/claude /app/log/api-bodies /app/videos /app/data/uploads

COPY build_assets/celery_worker.py \
     build_assets/videointent_task.py \
     build_assets/start_videointent-task.sh \
     /app/
COPY build_assets/cmwk_common/ /app/cmwk_common/
COPY build_assets/html_utility/intent.py \
     build_assets/html_utility/claude_cli.py \
     build_assets/html_utility/claude_inspect_full.js \
     /app/html_utility/

RUN chmod +x /app/start_videointent-task.sh \
    && chown -R aigc:aigc /app

# 5. 对齐 Claude CLI 运行期关键环境变量（与 htmlframes-image:0.1 保持一致）
ENV PYTHONUNBUFFERED=1 \
    IS_SANDBOX=1 \
    NO_OPEN_BROWSER=1 \
    CLAUDE_CONFIG_DIR=/app/log/claude \
    CLAUDE_CODE_DEBUG_LOGS_DIR=/app/log/claude-debug.log \
    CLAUDE_CODE_ENABLE_TELEMETRY=1 \
    CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS=1800000 \
    OTEL_LOG_RAW_API_BODIES=file:/app/log/api-bodies \
    PATH="/home/aigc/.local/bin:$PATH"

WORKDIR /app

# 继承 python-image:0.4 的 ENTRYPOINT ["/usr/local/bin/docker-entrypoint.sh"]（自动对齐 UID/GID 并 gosu aigc 执行 CMD）
CMD ["./start_videointent-task.sh"]
```

#### 3) `Dockerfile.create` 设计规格（产出 `videocreate-worker-image:0.1`）

- 继续基于 `FROM htmlframes-image:0.1`；
- 拷贝 `build_assets/`、安装 `/app/.claude/skills/`，入口设为 `CMD ["./start_videocreate-task.sh"]`（仅监听 `us_videocreate_queue`）。

---

### 4.4 双独立 Docker Compose 与挂载卷/环境变量隔离方案

#### 1) `docker-compose.intent.yml`（纯 CPU、最小挂载、可异机部署）

```yaml
name: videointent

services:
  videointent-worker:
    image: videointent-worker-image:0.1
    hostname: videointent-worker
    container_name: videointent-worker
    network_mode: host
    restart: unless-stopped
    dns:
      - 8.8.8.8
      - 1.1.1.1
      - 192.168.3.1
    environment:
      - AIGC_UID=${AIGC_UID:-1001}
      - AIGC_GID=${AIGC_GID:-1001}
      - TZ=Asia/Shanghai
      - INTENT_MOCK=false
      - CELERY_CONCURRENCY=${INTENT_CELERY_CONCURRENCY:-4}
      - CELERY_PREFETCH_MULTIPLIER=1
    env_file:
      - /home/aigc/data/env/.env_usmqdb
      - ${MODELKEY_ENV_FILE:-/home/aigc/data/env/.env_modelkey}
      - ${VIDEOINTENT_ENV_FILE:-/home/aigc/data/env/.env_videointent}
    volumes:
      - /etc/localtime:/etc/localtime:ro
      - /etc/timezone:/etc/timezone:ro
      - /home/aigc/data/aioutput/worker-logs/videointent-worker-logs:/app/log
      - /home/aigc/data/aioutput/worker-logs/videointent-worker-logs/claude:/app/log/claude
      - /home/aigc/data/aioutput/htmlvideo-intents:/app/videos
      # 同机部署时只读挂载上传目录；异机独立部署时可注释此行，自动走 LOCAL_NGINX_HOST HTTP 拉取
      - /home/aigc/data/userupload/aivoicelab:/app/data/uploads:ro
    extra_hosts:
      - "host.docker.internal:host-gateway"
```

#### 2) `docker-compose.create.yml`（GPU 绑定、跨区投递、独立日志与 SSH 控制目录）

```yaml
name: videocreate

services:
  videocreate-worker:
    image: videocreate-worker-image:0.1
    hostname: videocreate-worker
    container_name: videocreate-worker
    network_mode: host
    restart: unless-stopped
    dns:
      - 8.8.8.8
      - 1.1.1.1
      - 192.168.3.1
    deploy:
      resources:
        reservations:
          devices:
            - driver: nvidia
              device_ids: ['1']
              capabilities: [gpu]
    environment:
      - AIGC_UID=${AIGC_UID:-1001}
      - AIGC_GID=${AIGC_GID:-1001}
      - TZ=Asia/Shanghai
      - FILE_SYNC_TRANSPORT=quic
      - CELERY_CONCURRENCY=${CREATE_CELERY_CONCURRENCY:-1}
      - HTMLVIDEO_FRAME_VISUAL_REPAIR_ROUNDS=3
      - HTMLVIDEO_FRAME_HTML_REPAIR_ROUNDS=3
      - HTMLVIDEO_VERIFY_FIX_ROUNDS=3
    env_file:
      - /home/aigc/data/env/.env_usmqdb
      - ${MODELKEY_ENV_FILE:-/home/aigc/data/env/.env_modelkey}
      - ${VIDEOCREATE_ENV_FILE:-/home/aigc/data/env/.env_videocreate}
    volumes:
      - /etc/localtime:/etc/localtime:ro
      - /etc/timezone:/etc/timezone:ro
      - /home/aigc/data/aioutput/worker-logs/videocreate-worker-logs:/app/log
      - /home/aigc/data/aioutput/worker-logs/videocreate-worker-logs/claude:/app/log/claude
      - /home/aigc/data/aioutput/worker-logs/videocreate-worker-logs/codex:/app/log/codex
      - /home/aigc/data/aioutput/worker-logs/videocreate-worker-logs/grok:/app/log/grok
      - /home/aigc/data/agent/gemini:/root/.gemini
      - /home/aigc/data/aioutput/htmlvideos:/app/videos
      - /home/aigc/work/models/translate_models/fasttext_models:/app/models/fasttext_models:ro
      - /home/aigc/data/ssh_control/videocreate-worker:/app/data/ssh_control
      - /home/aigc/data/rsync/socat_rsync_proxies:/app/data/socat_rsync_proxies:ro
      - /home/aigc/.ssh:/mnt/ssh-keys:ro
    extra_hosts:
      - "host.docker.internal:host-gateway"
```

#### 3) 环境变量三层拆分审计对照表（`.env_usmqdb` + `.env_modelkey` + 各自专属 `.env`）

| 环境变量组 | `.env_usmqdb` (公共基建) | `.env_modelkey` (公共模型密钥) | `.env_videointent` (`intent` 专属) | `.env_videocreate` (`create` 专属) |
| :--- | :---: | :---: | :---: | :---: |
| `US_RABBITMQ_{HOST,PORT,USER,PASS}` | ✅ | - | 继承 | 继承 |
| `US_COMMON_USERSERVER_{HOST,PORT}` + 内部鉴权密钥 | ✅ | - | 继承 | 继承 |
| `ANTHROPIC_{AUTH_TOKEN,BASE_URL,MODEL,DEFAULT_*_MODEL}` | - | ✅ | 继承（可按需局部覆盖） | 继承（可按需局部覆盖） |
| `CLAUDE_CODE_{SUBAGENT_MODEL,DISABLE_*,MAX_CONTEXT_TOKENS}` | - | ✅ | 继承 | 继承 |
| `HTMLVIDEO_CLAUDE_INTENT_*` | - | - | ✅ | ❌ 无需 |
| `LOCAL_NGINX_HOST` / `HTMLVIDEO_UPLOAD_FETCH_TIMEOUT` | - | - | ✅（upload 文档读取） | ❌ 无需 |
| `CLAUDE_CODE_EFFORT_LEVEL` / `HTMLVIDEO_CLAUDE_{STORYBOARD,VISUAL*,FRAME_HTML,REPAIR,VERIFY}_*` | - | - | ❌ 无需 | ✅ |
| `MAIN_SERVER_{HOST,PORT}` / Caluma TTS 配置 | - | - | ❌ 无需 | ✅ |
| `QUIC_CLIENT_{HOST,PORT}` / `FILE_SYNC_TRANSPORT` / `REMOTE_HTMLVIDEO_SAVE_DIR` | - | - | ❌ 无需 | ✅ |

> **优先级说明**：Compose 按 `.env_usmqdb` → `.env_modelkey` → `.env_videointent` / `.env_videocreate` 顺序加载。平时统一在 `.env_modelkey` 轮换一次密钥即双边生效；若未来需要给 `intent` 单独切独立限流池或低延迟模型，只需在 `.env_videointent` 中覆盖相应键即可，无需改 Compose。

---

## 5. 潜在风险审计与防范矩阵

| 编号 | 风险项 | 触发场景 | 防范与加固措施 |
| :--- | :--- | :--- | :--- |
| **R1** | **异机部署时上传文件（`source=upload`）读取失败** | `videointent-worker` 迁往独立 CPU 主机，无本地 `/home/aigc/data/userupload/aivoicelab` 目录，且 `LOCAL_NGINX_HOST=192.168.3.9` 跨网段不可达 | 1. 异机部署前必验 `curl -I http://${LOCAL_NGINX_HOST}/uploads/...` 连通性；跨公网/跨区部署时在 `.env_videointent` 将 `LOCAL_NGINX_HOST` 配为可达的 `https://...` 或内网穿透地址。<br>2. 在 `intent.py` 增加启动期 `LOCAL_NGINX_HOST` 与本地 `uploads` 目录存在性自检日志（若本地目录为空且未配 `LOCAL_NGINX_HOST`，启动即打 `WARNING`）。 |
| **R2** | **异机部署时 RabbitMQ / UserServer 内网防火墙策略拦截** | 新节点 IP 未加入 `US_RABBITMQ_HOST:5672` 或 `US_COMMON_USERSERVER_HOST` 白名单 | 独立节点上线前执行连通性探针校验（AMQP 5672 握手 + `/inapi/updatetask` 鉴权连通测试）。 |
| **R3** | **切换发布瞬间在途长任务（`video_create` 5～15m）被强杀** | 直接 `stop_htmlvideo-worker.sh` 会中断正在渲染的视频任务，导致用户任务超时或重新投递 | 利用 RabbitMQ 多消费者特性做**零停机平滑切换**（详见第 6 节上线步骤）：先起新 `videointent-worker`，待旧容器在途 `video_create` 自然跑完空闲后再停旧容器、起新 `videocreate-worker`。 |
| **R4** | **多并发下 `videointent-worker` 的 Claude CLI 临时文件或工作目录碰撞** | `videointent-worker` 开启 `CELERY_CONCURRENCY=4` 多线程并发调用 `identify_intent` | 已审计 `htmlvideo_task.py:167`：`intent_file` 路径含 `{task_id}_{rand3:03d}_intent.json`，若同一 `uid` 同一天并发两个请求，`work_dir = os.path.dirname(output_file)` 为同一目录 `/app/videos/{today}/user{uid}`。虽然 `intent` profile 禁用了文件读写工具（`--tools ""`），但 Claude CLI 按 `cwd` 归档项目会话锁时可能共享目录。**加固措施**：将 `intent_file` 改为 `/app/videos/{today}/user{uid}/{task_id}/intent.json`（每任务独立子目录），确保 `concurrency=4~8` 时 `cwd` 100% 线程隔离！ |
| **R5** | **`stat/skill-timing.py` 统计脚本路径变化** | 拆分为两个日志目录后，原脚本默认只扫单个 `/app/log/claude/projects` | `skill-timing.py` 已支持 `--root <dir>` 参数；在运维文档中注明分别在对应容器或宿主机日志子目录执行统计。 |

---

## 6. 分阶段实施路线与零停机上线 / 回滚方案

### 6.1 实施步骤清单（4 个阶段）

1. **Phase 1 — 代码解耦与单测补齐**
   - 新增 `build_assets/videointent_task.py`（零 `torch`、零 `file_delivery`，并将 `intent_file` 路径优化为每 `task_id` 独立子目录以保证高并发 `cwd` 隔离；注：`relative_intent_file` 格式仍保持相对 `/app/videos` 路径兼容）。
   - 新增 `build_assets/videocreate_task.py`（独立承载 `task_video_create` 与 `initialize_file_delivery()`，`torch` 改为可选安全导入）。
   - 规范化 `build_assets/celery_worker.py` App 名称；对 `html_utility/intent.py` 补充 `HTMLVIDEO_UPLOAD_FETCH_TIMEOUT` 可配超时与启动自检提示。
   - 新增 `build_assets/start_videointent-task.sh` 与 `build_assets/start_videocreate-task.sh`。
   - 更新 `test_6b0fc5df_p0p1p2.py`、`test_2026_12_16_optimizations.py` 中的源码路径，并新增 `test_container_split.py` 验证：
     - `videointent_task` 导入不触发 `torch` 与 `file_delivery` 线程；
     - `task_video_intent` / `task_video_create` 注册名与路由队列完全匹配；
     - 并发执行 `video_intent` 时各任务的 `work_dir` 互不重叠。

2. **Phase 2 — 镜像与独立编排脚本落地**
   - 新增 `Dockerfile.intent`、`Dockerfile.create` 及 `build-videointent-image.sh`、`build-videocreate-image.sh`。
   - 新增 `docker-compose.intent.yml`、`docker-compose.create.yml`、`conf/env_videointent_example`、`conf/env_videocreate_example`。
   - 新增两套独立运维脚本：`{init,start,stop,stepin}_videointent-worker.sh` 与 `{init,start,stop,stepin}_videocreate-worker.sh`。

3. **Phase 3 — 同机双容器零停机灰度切换（Runbook）**
   1. **构建或确认 `python-image:0.4` 底座**：若本机 `docker images` 尚未构建 `python-image:0.4`，先在 `/home/aigc/work/aiservice/aivoice_service/aiflow-images/base-images/python-image` 执行 `./build-python-image-cn.sh`（海外机器用 `./build-python-image.sh`）。
   2. **准备配置与目录**：在宿主机准备 `/home/aigc/data/env/.env_videointent` 与 `.env_videocreate`（可直接从现网 `.env_htmlvideo` 复制后按需裁剪），分别执行 `./init_videointent-worker.sh` 与 `./init_videocreate-worker.sh`。
   3. **构建双业务镜像**：执行 `./build-videointent-image.sh`（默认 `BUILD_REGION=cn`，支持传 `intl`）与 `./build-videocreate-image.sh`。
   4. **先行上线 `videointent-worker`（零中断）**：
      - 执行 `./start_videointent-worker.sh` 启动 `videointent-worker`（`concurrency=4`）。
      - 此时 `us_videointent_queue` 由新容器高并发分流消费，观察 `videointent_worker.log` 确认真实请求（含 `article` 与 `upload`）耗时 ~4–7s 且 `updatetask` 返回 `ret=0`。
   5. **排空旧容器并上线 `videocreate-worker`**：
      - 查看旧 `htmlvideo-worker` 日志，待当前在途 `video_create` 任务输出 `async_sync_complete`（无在途任务）后，执行 `./stop_htmlvideo-worker.sh` 下线旧混部容器。
      - 立即执行 `./start_videocreate-worker.sh` 启动 `videocreate-worker`。
      - 观察 `videocreate_worker.log` 确认 `init_socat_summary`、`async_sync_workers_started` 及 GPU 探针 `nvidia-smi -L` 正常。

4. **Phase 4 — 异机独立部署迁移（后续按需执行）**
   - **部署 `videointent-worker` 至独立 CPU 节点**：仅需同步或拉取 `videointent-worker-image:0.1` + `docker-compose.intent.yml` + `.env_usmqdb` + `.env_videointent`（注释掉本地 `uploads` 卷，配置可达的 `LOCAL_NGINX_HOST`），无需安装 NVIDIA 驱动与 SSH 同步密钥。
   - **部署/横向扩容 `videocreate-worker` 至多台 GPU 节点**：仅需 `videocreate-worker-image:0.1` + `docker-compose.create.yml` + `.env_usmqdb` + `.env_videocreate` + `.ssh` / `socat_rsync_proxies`。

### 6.2 一键回滚方案（Rollback Plan）

- 若双容器上线后任一环节出现非预期环境异常，可在 **10 秒内无损回滚**（因上下游队列与数据库 schema 零改动）：
  1. `./stop_videointent-worker.sh && ./stop_videocreate-worker.sh`
  2. `./start_htmlvideo-worker.sh`（直接拉起原 `htmlvideo-worker-image:0.1` 混部容器恢复消费两条队列）。

---

## 7. 验收核对清单（Acceptance Checklist）

- [ ] **构建隔离**：`videointent-worker-image:0.1` 与 `videocreate-worker-image:0.1` 独立构建成功；修改 `frame_html.py` 或 `skills/*` 不影响 `intent` 运行。
- [ ] **副作用清零**：`videointent-worker` 容器内 `ps / threading` 无 `file-delivery-slot-*` 线程，启动日志无 `init_socat_*` / `get_device: Using GPU`，未挂载 GPU 与 `.ssh` 时零报错启动。
- [ ] **并发不阻塞**：当 `videocreate-worker` 正在执行长耗时渲染任务时，连续并发投递 4 个 `task_video_intent` 任务，`videointent-worker` 均在 <10s 内立即消费并返回 `TaskStatus.COMPLETE`，零排队等待。
- [ ] **上传链路双模可用**：`task_video_intent` 在 `source="upload"`（`.txt` / `.docx` / `.pdf`）下，本地挂载模式与移除挂载走 `LOCAL_NGINX_HOST` HTTP 回退模式均能正确提取文本并回传 `intent['content']`。
- [ ] **独立启停互不干扰**：执行 `./stop_videocreate-worker.sh` 重启或发版 `videocreate-worker` 期间，`videointent-worker` 容器保持 `Up` 状态持续正常服务。
- [ ] **单测全绿**：`build_assets/test/` 既有单测与新增 `test_container_split.py` 全部通过。
