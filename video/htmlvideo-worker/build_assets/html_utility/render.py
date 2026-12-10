import math
import os
import shutil
import subprocess
import logging
import time

# 16 workers 与 V8 堆配合的实测基准见 /app/log/docs/render-259s-analysis.md:
# 软渲染 6 workers 时 capture 占 85%(259.3s);--workers 16 约 1.6x;加 GPU 光栅+NVENC 实测 36.8s(6.9x)
RENDER_WORKERS = "16"
RENDER_NODE_OPTIONS = "--max-old-space-size=8192"
STDOUT_TAIL_CHARS = 4000


def gpu_available(logger: logging.Logger | None = None) -> bool:
    """NVIDIA GPU 可用性探针:nvidia-smi -L 成功且列出 GPU 即真,瞬时失败重试 1 次,否则告警并回退软渲染。"""
    if shutil.which("nvidia-smi") is None:
        if logger:
            logger.warning("GPU probe skipped: nvidia-smi not found; falling back to CPU software render")
        return False
    last_err = ""
    for attempt in range(2):
        try:
            probe = subprocess.run(
                ["nvidia-smi", "-L"],
                capture_output=True,
                text=True,
                timeout=10,
            )
            if probe.returncode == 0 and "GPU" in probe.stdout:
                return True
            last_err = f"rc={probe.returncode} out={probe.stdout.strip()[:120]} err={probe.stderr.strip()[:120]}"
        except Exception as e:
            last_err = repr(e)
        if attempt == 0:
            time.sleep(1.0)
    if logger:
        logger.warning(
            "GPU probe failed after retry (%s); falling back to CPU software render (+~45s slower)",
            last_err,
        )
    return False


def build_render_cmd(project_dir: str, output_path: str, logger: logging.Logger | None = None):
    cmd = [
        "npx",
        "hyperframes",
        "render",
        str(project_dir),
        "--quality",
        "high",
        "--workers",
        RENDER_WORKERS,
    ]
    if gpu_available(logger=logger):
        # --browser-gpu 解除 shader-transitions 的软截图强制,capture 切 beginFrame(215s -> ~15s);
        # --gpu 编码切 NVENC。无 GPU 主机回落纯 --workers 16(标定还可顺带被跳过)。
        cmd += ["--gpu", "--browser-gpu"]
    cmd += ["--output", output_path]
    return cmd


def render_video(
    logger: logging.Logger,
    project_dir: str,
    video_name: str,
    task_id: str = "",
):
    ret = 0
    msg = "ok"

    output_path = os.path.join(project_dir, video_name)
    cmd = build_render_cmd(project_dir, output_path, logger=logger)
    env = {**os.environ, "NODE_OPTIONS": RENDER_NODE_OPTIONS}
    logger.info("+ %s", " ".join(cmd))
    proc = subprocess.run(cmd, capture_output=True, text=True, env=env)
    tail_out = (proc.stdout or "")[-STDOUT_TAIL_CHARS:]
    tail_err = (proc.stderr or "")[-STDOUT_TAIL_CHARS:]
    if proc.returncode != 0:
        ret = 1
        msg = (
            f"cmd:{' '.join(cmd)}, returncode:{proc.returncode}, "
            f"stdout:{tail_out}, stderr:{tail_err}"
        )
        logger.error("render_video task_id:%s %s", task_id, msg)
        return ret, msg
    # 成功路径也记录 CLI 摘要(rendered in Xm Y.Zs / workers / GPU 标注),
    # 使 render 阶段可纳入 /app/log/stat/skill-timing.py 的统一统计口径
    summary = [line for line in tail_out.strip().splitlines() if line.strip()][-6:]
    logger.info("render_video task_id:%s ok, cli_tail:\n%s", task_id, "\n".join(summary))
    return ret, msg


def probe_video_duration_s(
    output_path: str,
    logger: logging.Logger | None = None,
    timeout_s: float = 5.0,
) -> float | None:
    """使用 ffprobe 读取渲染成品 MP4 的真实媒体时长（秒）；任何异常安全降级返回 None。"""
    if not output_path or not os.path.isfile(output_path):
        return None
    if shutil.which("ffprobe") is None:
        if logger:
            logger.warning("probe_video_duration_s skipped: ffprobe not found on PATH")
        return None
    try:
        proc = subprocess.run(
            [
                "ffprobe",
                "-v", "error",
                "-show_entries", "format=duration",
                "-of", "default=noprint_wrappers=1:nokey=1",
                output_path,
            ],
            capture_output=True,
            text=True,
            timeout=timeout_s,
        )
        if proc.returncode != 0:
            if logger:
                logger.warning(
                    "ffprobe duration failed rc=%s stderr=%s path=%s",
                    proc.returncode, (proc.stderr or "").strip()[:200], output_path,
                )
            return None
        val = float((proc.stdout or "").strip())
        if not math.isfinite(val) or val <= 0:
            if logger:
                logger.warning("ffprobe duration non-positive/non-finite val=%r path=%s", val, output_path)
            return None
        return val
    except Exception as exc:
        if logger:
            logger.warning("ffprobe duration exception path=%s err=%s", output_path, exc)
        return None