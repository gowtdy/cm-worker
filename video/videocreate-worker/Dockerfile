FROM htmlframes-image:0.1

USER root

# 创建 /app 目录并拷贝完整视频生成流水线资源
RUN mkdir -p /app
COPY build_assets/ /app/

# 创建日志与工作目录并设置权限
RUN mkdir -p /app/log /app/log/claude /app/log/codex /app/log/grok /app/output /app/data \
    && chmod -R 755 /app \
    && chmod -R 777 /app/log /app/log/claude /app/log/codex /app/log/grok /app/output /app/data \
    && chmod +x /app/start_videocreate-task.sh

# 安装 HyperFrames agent skills（Claude Code 从 /app/.claude/skills/ 加载）
RUN mkdir -p /app/.claude/skills \
    && for skill in /app/skills/*/; do \
         name="$(basename "$skill")"; \
         [ "$name" = "_meta" ] && continue; \
         cp -a "$skill" "/app/.claude/skills/"; \
       done

RUN mkdir -p /root/.gemini/antigravity-cli
COPY conf/agy_settings.json /root/.gemini/antigravity-cli/settings.json

COPY entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh

ENV PATH="/home/aigc/.local/bin:$PATH"

WORKDIR /app

ENTRYPOINT ["/entrypoint.sh"]
CMD ["./start_videocreate-task.sh"]
