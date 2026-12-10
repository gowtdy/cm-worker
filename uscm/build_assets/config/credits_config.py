# -*- coding: utf-8 -*-
"""各模块积分预扣规则与计算逻辑。"""

# TTS：每 200 字符 1 积分（标准四舍五入，非空文本最低 1 积分）
TTS_CHARS_PER_CREDIT = 200

# Video Intent：固定预扣积分
VIDEO_INTENT_CREDITS = 1

# Sound：固定预扣积分
SOUND_EFFECT_CREDITS = 3

# Video Create：按时长档位（秒）预扣积分
VIDEO_DURATION_CREDITS_MAP = {
    30: 99,
    60: 99,
    120: 149,
    180: 199,
    300: 299,
}
DEFAULT_VIDEO_CREATE_CREDITS = 99


def estimate_tts_credits(text: str) -> int:
    """按文本字符数预估 TTS 积分扣减额：每 200 字符 1 积分，标准四舍五入，最低 1 积分。"""
    char_count = len(text or "")
    if char_count <= 0:
        return 0
    return max(1, (char_count + TTS_CHARS_PER_CREDIT // 2) // TTS_CHARS_PER_CREDIT)

def estimate_video_sound_credits() -> int:
    """预估视频意图识别积分扣减额。"""
    return SOUND_EFFECT_CREDITS

def estimate_video_intent_credits() -> int:
    """预估视频意图识别积分扣减额。"""
    return VIDEO_INTENT_CREDITS

def estimate_video_credits(duration: int) -> int:
    """根据用户指定的视频时长（秒）预估视频生成积分扣减额。"""
    return VIDEO_DURATION_CREDITS_MAP.get(duration, DEFAULT_VIDEO_CREATE_CREDITS)
