#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Standalone Celery worker entrypoint for task_video_create (GPU render + async file delivery)."""

import gc
import os
import random
import shutil
import socket
import time

try:
    import torch
except ImportError:
    torch = None

from celery_worker import celery_app
from cmwk_common.credits_policy import normalize_domain, resolve_video_settle_credits
from cmwk_common.log import clear_reqid, set_reqid, setup_logger
from cmwk_common.module_enum import TaskStatus
from cmwk_common.userserver_worker import update_task_status
from cmwk_common.util import gen_res_dict
from config.settings import (
    get_file_sync_transport,
    get_quic_client_host,
    get_quic_client_port,
    get_remote_htmlvideosave_dir,
)
from html_utility.claude_cli import cleanup_api_bodies
from html_utility.create_pipeline import (
    finalize_progress,
    parallel_caption_frames,
    parallel_tts_visual,
    report_progress,
    step_init,
    step_render,
    step_storyboard,
    step_verify,
)
from html_utility.render import probe_video_duration_s
from html_utility.video_constant import resolve_video_language
from utility.file_delivery import (
    SyncJob,
    enqueue_delivery_job,
    resolve_delivery_transport,
    start_file_delivery,
)
from utility.quic_http_transport import QuicHttpTransport
from utility.samearea_http_transport import SameAreaHttpTransport
from utility.socat_rsyc_util import (
    RsyncTransport,
    get_socat_proxy_configs,
    initialize_ssh_connections_for_proxies,
)

if torch is not None:
    from utility.gpu_util import cuda_error_handler
else:
    def cuda_error_handler(_logger):
        def decorator(func):
            return func
        return decorator

os.environ.setdefault("CUDA_LAUNCH_BLOCKING", "0")
os.environ.setdefault("TORCH_USE_CUDA_DSA", "0")
os.environ.setdefault("PYTORCH_CUDA_ALLOC_CONF", "expandable_segments:True")

logger = setup_logger(
    logger_name="videocreate_worker",
    log_file=os.getenv("VIDEOCREATE_LOG_FILE", "/app/log/videocreate_worker.log"),
    console_level="DEBUG",
    file_level="DEBUG",
)

DATE_FORMAT = "%Y-%m-%d %H:%M:%S"
DAY_FORMAT = "%Y-%m-%d"
WORKER_HOSTNAME = socket.gethostname()


def _cleanup_gpu_cache(log, stage: str = "task end") -> None:
    if torch is None:
        return
    try:
        if torch.cuda.is_initialized() and torch.cuda.is_available():
            torch.cuda.synchronize()
            torch.cuda.empty_cache()
            gc.collect()
    except Exception as cleanup_err:
        log.warning(f"GPU cleanup failed at {stage}: {cleanup_err}")


def _fail(log, task_id, domain, msg):
    log.error(f"task_id:{task_id} {msg}")
    finalize_progress(task_id)
    update_task_status(log, task_id, domain, TaskStatus.FAILED, payload_msg=msg)
    return gen_res_dict(1, msg)


def _ok(log, task_id, domain, status, info_msg):
    report_progress(log, task_id, domain, status, info_msg)


@celery_app.task(name="task_video_create")
@cuda_error_handler(logger)
def video_create(payload):
    payload = payload if isinstance(payload, dict) else {}
    uid = payload.get("uid", "")
    email = payload.get("email", "")
    task_id = payload.get("task_id", "") or "0"
    domain = normalize_domain(payload.get("domain", ""))
    set_reqid(task_id)
    try:
        intent_taskid = str(payload.get("intent_taskid", "") or "")
        content = str(payload.get("content", "") or "")
        aspect = payload.get("aspect")
        style = payload.get("style")
        duration = payload.get("duration")
        modelcat = str(payload.get("modelcat", "english") or "english")
        modelname = str(payload.get("modelname", "") or "")
        model_entry = payload.get("model_entry")
        message = str(payload.get("message", "") or "")
        angle = str(payload.get("angle", "") or "")
        arc = str(payload.get("arc", "") or "")
        audience = str(payload.get("audience", "") or "")
        name = str(payload.get("name", "") or "")
        summary = str(payload.get("summary", "") or "")
        customization = str(payload.get("customization", "") or "")
        notes = str(payload.get("notes", "") or "")

        language, lang_matched = resolve_video_language(
            modelcat, model_entry=model_entry, default="en"
        )
        if not lang_matched:
            logger.warning(
                f"task_id:{task_id} unrecognized modelcat:{modelcat!r}, "
                f"fallback language to {language!r}"
            )

        logger.info(
            f'task_id:{task_id} htmlvideo start domain:{domain} aspect:{aspect} style:{style} '
            f'duration:{duration} language:{language} modelcat:{modelcat} modelname:{modelname} '
            f'message:{message} angle:{angle} arc:{arc} audience:{audience} name:{name} intent_taskid:{intent_taskid} '
            f'summary:{summary} customization:{customization} notes:{notes}'
        )
        if len(content.strip()) == 0:
            msg = f"content is empty, task_id:{task_id}, worker:{WORKER_HOSTNAME}!"
            return _fail(logger, task_id, domain, msg)

        localtime = time.localtime(time.time())
        today = time.strftime(DAY_FORMAT, localtime)
        datetime_str = time.strftime("%Y%m%d%H%M%S", localtime)
        random_number = random.randint(1, 1000)
        start_time = time.time()
        cost_init = 0.0
        cost_storyboard = 0.0
        cost_audio = 0.0
        cost_visual = 0.0
        cost_caption = 0.0
        cost_packets = 0.0
        cost_frame_html = 0.0
        cost_verify = 0.0
        cost_render = 0.0

        video_dir = os.getenv("VIDEOCREATE_OUTPUT_DIR", "/app/videos")
        project_dir = f"{video_dir}/{today}/user{uid}/{task_id}"
        video_name = f"{task_id}_{datetime_str}_{random_number:03d}.mp4"
        if os.path.isdir(project_dir) and os.listdir(project_dir):
            logger.warning(
                f"task_id:{task_id} project_dir already exists and non-empty (redelivered task), "
                f"cleaning before hyperframes init: {project_dir}"
            )
            shutil.rmtree(project_dir)
        os.makedirs(project_dir, exist_ok=True)

        # hyperframes init 要求目标目录为空；BRIEF.md 必须在 init 之后写入
        # aspect 为 landscape/portrait 等，对应 hyperframes --resolution preset
        r = step_init(
            logger,
            project_dir,
            resolution=aspect,
            content=content,
            message=message,
            aspect=aspect,
            duration=duration,
            language=language,
            audience=audience,
            angle=angle,
            summary=summary,
            customization=customization,
            notes=notes,
            style_preset=style,
            arc=arc,
            voice=f"{modelcat}|{modelname}".strip("|") or None,
            task_id=task_id,
        )
        cost_init = r.cost
        if r.ret != 0:
            return _fail(logger, task_id, domain, r.msg)
        _ok(
            logger,
            task_id,
            domain,
            TaskStatus.VIDEO_INITED,
            f"task_id:{task_id} htmlvideo initialized, project_dir:{project_dir} "
            f"cost:{cost_init:.1f}s",
        )

        r = step_storyboard(logger, project_dir)
        cost_storyboard = r.cost
        if r.ret != 0:
            return _fail(logger, task_id, domain, r.msg)
        _ok(
            logger,
            task_id,
            domain,
            TaskStatus.VIDEO_STORIED,
            f"task_id:{task_id} storyboard built, storyboard_path:{r.path}, "
            f"project_dir:{project_dir} cost:{cost_storyboard:.1f}s",
        )

        tv = parallel_tts_visual(
            logger, project_dir, modelcat, modelname, task_id, domain,
        )
        cost_audio = tv.tts.cost
        cost_visual = tv.visual.cost
        if tv.tts.ret != 0:
            return _fail(logger, task_id, domain, tv.tts.msg)
        if tv.visual.ret != 0:
            return _fail(logger, task_id, domain, tv.visual.msg)

        cf = parallel_caption_frames(logger, project_dir, task_id, domain)
        cost_caption = cf.caption.cost
        cost_packets = cf.frames.extra_costs.get("packets", 0.0)
        cost_frame_html = cf.frames.extra_costs.get("frame_html", 0.0)
        if cf.caption.ret != 0:
            return _fail(logger, task_id, domain, cf.caption.msg)
        if cf.frames.ret != 0:
            return _fail(logger, task_id, domain, cf.frames.msg)

        r = step_verify(logger, project_dir)
        cost_verify = r.cost
        if r.ret != 0:
            return _fail(logger, task_id, domain, r.msg)
        _ok(
            logger,
            task_id,
            domain,
            TaskStatus.VIDEO_VERIFIED,
            f"task_id:{task_id} frame verified, contact_sheet_path:{r.path}, "
            f"project_dir:{project_dir} cost:{cost_verify:.1f}s",
        )

        r = step_render(logger, project_dir, video_name, task_id)
        cost_render = r.cost
        if r.ret != 0:
            return _fail(logger, task_id, domain, r.msg)
        _ok(
            logger,
            task_id,
            domain,
            TaskStatus.VIDEO_RENDERED,
            f"task_id:{task_id} video rendered, video_name:{video_name}, "
            f"project_dir:{project_dir} cost:{cost_render:.1f}s",
        )

        output_file = video_name
        output_path = f"{project_dir}/{output_file}"
        delivery_transport = resolve_delivery_transport(email)
        proxies = get_socat_proxy_configs() if delivery_transport == "rsync" else []
        # short_uri_prefix: sync success -> /outdt{prefix}/file; complete only after async sync
        short_uri_prefix = f"/video/{today}/user{uid}"
        remote_target_dir = f"{get_remote_htmlvideosave_dir()}/{today}/user{uid}"

        if (
            not output_path
            or not output_file
            or not os.path.isfile(output_path)
            or os.path.getsize(output_path) <= 0
        ):
            msg = (
                f"htmlvideo output missing or empty before sync, task_id:{task_id}, "
                f"output_path:{output_path}, worker:{WORKER_HOSTNAME}"
            )
            return _fail(logger, task_id, domain, msg)

        actual_credits_cost = None
        try:
            target_duration_int = int(duration) if duration is not None else None
        except (TypeError, ValueError):
            target_duration_int = None
        actual_duration_s = probe_video_duration_s(output_path, logger=logger)
        if actual_duration_s is not None:
            actual_credits_cost = resolve_video_settle_credits(
                domain, actual_duration_s, target_duration=target_duration_int,
            )
            logger.info(
                f"task_id:{task_id} domain:{domain} video_credits_settle "
                f"target_duration:{target_duration_int}s actual_duration:{actual_duration_s:.2f}s "
                f"actual_credits_cost:{actual_credits_cost}"
            )
        else:
            logger.warning(
                f"task_id:{task_id} domain:{domain} probe_video_duration_s returned None "
                f"for output_path:{output_path}, settling without actual_credits_cost override"
            )

        # 入队投递前收口所有过程态上报，避免 VIDEO_RENDERED 晚于投递 COMPLETE/FAILED 到达 UserServer
        finalize_progress(task_id)

        sync_job = SyncJob(
            source_file=output_path,
            target_dir=remote_target_dir,
            task_id=task_id,
            short_uri_prefix=short_uri_prefix,
            output_file=output_file,
            proxies=list(proxies),
            transport=delivery_transport,
            domain=domain,
            actual_credits_cost=actual_credits_cost,
        )
        if not enqueue_delivery_job(logger, sync_job):
            msg = (
                f"enqueue sync failed, queue full or workers down, "
                f"task_id:{task_id}, worker:{WORKER_HOSTNAME}"
            )
            return _fail(logger, task_id, domain, msg)

        cost_total = time.time() - start_time
        logger.info(
            f"task_id:{task_id}, htmlvideo finish, sync enqueued, transport:{delivery_transport} "
            f"time[init:{cost_init:.1f}s storyboard:{cost_storyboard:.1f}s audio:{cost_audio:.1f}s "
            f"visual:{cost_visual:.1f}s caption:{cost_caption:.1f}s packets:{cost_packets:.1f}s "
            f"frame_html:{cost_frame_html:.1f}s verify:{cost_verify:.1f}s render:{cost_render:.1f}s "
            f"total:{cost_total:.1f}s]"
        )

        return f"Processed: {task_id}"
    except Exception as e:
        msg = f"Error in video_create for task_id:{task_id}, worker:{WORKER_HOSTNAME}: {e}"
        return _fail(logger, task_id, domain, msg)
    finally:
        _cleanup_gpu_cache(logger, stage="video_create finally")
        clear_reqid()


def initialize_file_delivery():
    """Warm socat for cross-region rsync/quic fallback; LAN VIDEO uses HTTP."""
    cross_transport = get_file_sync_transport()
    try:
        socat_proxies = get_socat_proxy_configs()
        logger.info(f"init_socat_start proxies={len(socat_proxies)}")
        results = initialize_ssh_connections_for_proxies(logger, socat_proxies)
        success_count = sum(1 for success in results.values() if success)
        total_count = len(results)
        logger.info(f"init_socat_summary success={success_count} total={total_count}")
        if success_count < total_count:
            failed_servers = [server_key for server_key, success in results.items() if not success]
            logger.warning(f"init_socat_partial_fail failed={failed_servers}")
    except Exception as e:
        logger.warning(f"init_socat_proxies_fail error={e}")

    if cross_transport == "quic":
        quic_host = get_quic_client_host()
        quic_port = get_quic_client_port()
        logger.info(
            f"init_quic_transport host={quic_host} port={quic_port} "
            f"(socat SSH warmed for quic fallback)"
        )
        if not quic_host or not quic_port:
            logger.error("init_quic_missing_endpoint QUIC_CLIENT_HOST/PORT unset")

    transports = {
        "rsync": RsyncTransport(),
        "http": SameAreaHttpTransport(),
    }
    if cross_transport == "quic":
        transports["quic"] = QuicHttpTransport(biz_type="video")

    try:
        start_file_delivery(logger, transports)
    except Exception as start_err:
        logger.error(f"start_file_delivery failed: {start_err}")


if os.getenv("HTMLVIDEO_SKIP_STARTUP_INIT", "") != "1":
    initialize_file_delivery()
    try:
        cleanup_api_bodies(logger=logger)
    except Exception as _cleanup_err:
        logger.warning(f"startup cleanup_api_bodies failed: {_cleanup_err}")
