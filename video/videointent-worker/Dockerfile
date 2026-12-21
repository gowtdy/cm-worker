ARG BASE_IMAGE=python-image:0.4
FROM ${BASE_IMAGE}

# cn: 清华 apt/pypi + npmmirror；intl: 官方源
ARG BUILD_REGION=cn
ARG NODE_VERSION=24.21.0
ARG CLAUDE_CODE_VERSION=2.1.266

USER root

# 1. 安装轻量系统依赖（curl/xz 用于安装 Node+Claude；poppler-utils 提供 pdftotext 作为 PDF 文本提取兜底）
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

# 4. 清理 python-image 底座 /app 残留，仅拷贝 intent 最小白名单文件（零 skills / 零渲染脚本 / 零 GPU 依赖）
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

# 继承 python-image:0.4 的 ENTRYPOINT ["/usr/local/bin/docker-entrypoint.sh"]（自动对齐 AIGC_UID/GID 并 gosu aigc 运行）
CMD ["./start_videointent-task.sh"]
