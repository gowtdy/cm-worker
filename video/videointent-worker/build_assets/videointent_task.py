#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Standalone Celery worker entrypoint for task_video_intent (CPU-only, zero GPU/file_delivery)."""

import json
import os
import random
import socket
import time

from celery_worker import celery_app
from cmwk_common.credits_policy import normalize_domain
from cmwk_common.log import clear_reqid, set_reqid, setup_logger
from cmwk_common.module_enum import TaskStatus
from cmwk_common.userserver_worker import update_task_status
from cmwk_common.util import gen_res_dict
from html_utility.claude_cli import cleanup_api_bodies
from html_utility.intent import (
    INTENT_FILENAME,
    check_upload_source_config,
    identify_intent,
    load_upload_content,
)

logger = setup_logger(
    logger_name="videointent_worker",
    log_file=os.getenv("VIDEOINTENT_LOG_FILE", "/app/log/videointent_worker.log"),
    console_level="DEBUG",
    file_level="DEBUG",
)

DAY_FORMAT = "%Y-%m-%d"
WORKER_HOSTNAME = socket.gethostname()


def _resolve_intent_paths(uid: str, task_id: str, today: str, rand3: int) -> tuple[str, str]:
    """Build per-task isolated directory path so concurrent intent workers never share cwd."""
    video_dir = os.getenv("VIDEOINTENT_OUTPUT_DIR", "/app/videos")
    safe_task_id = str(task_id or "0").replace("/", "_")
    relative_intent_file = f"{today}/user{uid}/{safe_task_id}/{safe_task_id}_{rand3:03d}_{INTENT_FILENAME}"
    intent_file = os.path.join(video_dir, relative_intent_file)
    return relative_intent_file, intent_file


@celery_app.task(name="task_video_intent")
def video_intent(payload):
    payload = payload if isinstance(payload, dict) else {}
    uid = payload.get("uid", "")
    task_id = payload.get("task_id", "") or "0"
    domain = normalize_domain(payload.get("domain", ""))
    content = str(payload.get("content", "") or "")
    source = str(payload.get("source", "article") or "article")
    uri = str(payload.get("uri", "") or "")
    set_reqid(task_id)
    try:
        logger.info(
            f"task_id:{task_id} video_intent start domain:{domain} source:{source} uri:{uri}"
        )
        # 与前端 sourceFields / uscm validate 一致：article → content；upload → uri
        if source == "article":
            if len(content.strip()) == 0:
                ret = 1
                msg = f"content is empty, task_id:{task_id}, worker:{WORKER_HOSTNAME}!"
                logger.warning(f"msg: {msg}")
                update_task_status(logger, task_id, domain, TaskStatus.FAILED, payload_msg=msg)
                return gen_res_dict(ret, msg)
        elif source == "upload":
            if len(uri.strip()) == 0:
                ret = 1
                msg = f"uri is empty, task_id:{task_id}, worker:{WORKER_HOSTNAME}!"
                logger.warning(f"msg: {msg}")
                update_task_status(logger, task_id, domain, TaskStatus.FAILED, payload_msg=msg)
                return gen_res_dict(ret, msg)
            if not content.strip():
                try:
                    content = load_upload_content(uri, logger=logger)
                except Exception as load_err:
                    ret = 1
                    msg = (
                        f"load_upload_content failed for uri:{uri}, "
                        f"task_id:{task_id}, worker:{WORKER_HOSTNAME}: {load_err}"
                    )
                    logger.warning(f"msg: {msg}")
                    update_task_status(logger, task_id, domain, TaskStatus.FAILED, payload_msg=msg)
                    return gen_res_dict(ret, msg)
        else:
            ret = 1
            msg = f"source:{source} is invalid, task_id:{task_id}, worker:{WORKER_HOSTNAME}!"
            logger.warning(f"msg: {msg}")
            update_task_status(logger, task_id, domain, TaskStatus.FAILED, payload_msg=msg)
            return gen_res_dict(ret, msg)

        localtime = time.localtime(time.time())
        today = time.strftime(DAY_FORMAT, localtime)
        start_time = time.time()

        rand3 = random.randint(0, 999)
        relative_intent_file, intent_file = _resolve_intent_paths(uid, task_id, today, rand3)
        if os.getenv("INTENT_MOCK", "false").strip().lower() == "true":
            intent = {
                "name": "Buy, Hold, Sell",
                "message": (
                    "Analyzing a stock's fundamentals and market signals tells you "
                    "whether it's worth buying and when it's time to sell."
                ),
                "angle": "how-to",
                "arc": "",
                "audience": (
                    "Beginner to intermediate individual investors who want a "
                    "practical framework for buy and sell decisions"
                ),
                "summary": (
                    "A practical how-to on evaluating stocks: how to judge whether a "
                    "stock is worth buying, and how to recognize the right time to sell. "
                    "Aimed at everyday investors, it turns a common question into a clear, "
                    "actionable decision framework."
                ),
                "customization": (
                    "Two-part structure: first, how to analyze whether a stock is worth "
                    "buying; second, how to determine when to sell."
                ),
            }
        else:
            intent = identify_intent(intent_file, content, logger=logger)

        intent["filename"] = relative_intent_file
        intent["content"] = content
        intent_json = json.dumps(intent, ensure_ascii=False)
        cost = time.time() - start_time
        logger.info(
            f"task_id:{task_id} video_intent done name:{intent.get('name')} "
            f"file:{intent_file} cost:{cost:.1f}s"
        )
        update_task_status(
            logger,
            task_id,
            domain,
            TaskStatus.COMPLETE,
            payload_msg="ok",
            generate_content=intent_json,
        )
        return gen_res_dict(0, "ok", {"intent": intent, "intent_file": intent_file})
    except Exception as e:
        logger.error(
            f"Error in recognize_intent for task_id:{task_id}, worker:{WORKER_HOSTNAME}: {e}"
        )
        msg = f"Error in recognize_intent for task_id:{task_id}, worker:{WORKER_HOSTNAME}: {e}"
        update_task_status(logger, task_id, domain, TaskStatus.FAILED, payload_msg=msg)
        return gen_res_dict(1, msg)
    finally:
        clear_reqid()


if os.getenv("HTMLVIDEO_SKIP_STARTUP_INIT", "") != "1":
    try:
        check_upload_source_config(logger)
    except Exception as _cfg_err:
        logger.warning(f"startup check_upload_source_config failed: {_cfg_err}")

    try:
        cleanup_api_bodies(logger=logger)
    except Exception as _cleanup_err:
        logger.warning(f"startup cleanup_api_bodies failed: {_cleanup_err}")
