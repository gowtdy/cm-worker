ARG BASE_IMAGE=python-image:0.5
FROM ${BASE_IMAGE}

USER root

RUN mkdir -p /app/log /app/cmwk_common /app/html_utility /app/videos /app/data/uploads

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

WORKDIR /app

# 继承 python-image 的 ENTRYPOINT ["/usr/local/bin/docker-entrypoint.sh"]（自动对齐 AIGC_UID/GID 并 gosu aigc 运行）
CMD ["./start_videointent-task.sh"]
