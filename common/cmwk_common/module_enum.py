import datetime
from enum import Enum, IntEnum
from typing import Optional


class AuthEnum(Enum):
    ECHOBAT_AUTH = "echobeat_auth"
    AIVOICELAB_AUTH = "aivoice_auth"
    TIKTOKVOICE_AUTH = "tiktokvoice_auth"
    CALUMA_AUTH = "caluma_auth"


class UserEnum(Enum):
    ECHOBAT_USER = "echobeat_user"
    AIVOICELAB_USER = "aivoice_user"
    TIKTOKVOICE_USER = "tiktokvoice_user"
    CALUMA_USER = "caluma_user"


class SubscriptionStatus(IntEnum):
    """用户订阅状态（对应 UserServer user_subscript）"""
    UNSUBSCRIBED = 0      # 未订阅（usable_lastday 为空）
    ACTIVE = 1            # 订阅有效（usable_lastday >= 今天）
    EXPIRED = 100         # 订阅已过期（usable_lastday 早于今天）
    LIMIT_EXCEEDED = 101  # 有效期内，额度已用完

    @classmethod
    def resolve(
        cls,
        lastday: Optional[datetime.date],
        total_credits: Optional[int] = None,
        used_credits: Optional[int] = None,
        current_date: Optional[datetime.date] = None,
    ) -> "SubscriptionStatus":
        """根据有效期与额度计算用户订阅状态。"""
        if lastday is None:
            return cls.UNSUBSCRIBED
        if current_date is None:
            current_date = datetime.datetime.now().date()
        if lastday < current_date:
            return cls.EXPIRED
        if total_credits is not None and total_credits > 0 and (used_credits or 0) >= total_credits:
            return cls.LIMIT_EXCEEDED
        return cls.ACTIVE


class ToolType(Enum):
    """定义记录类型 - 整数值（手动指定）"""
    COVER = 1
    VOCAL_ISOLATOR = 2
    VOCAL_REMOVER = 3
    AUDIO_EXTRACTOR = 4


class TaskStatus(Enum):
    """定义任务状态"""
    QUEUED = "queued"
    PROCESSING = "processing"
    COMPLETE = "complete"
    FAILED = "failed"
    # video 生成过程状态
    VIDEO_INITED = "video_inited"
    VIDEO_STORIED = "video_storied"
    VIDEO_TTSED = "video_ttsed"
    VIDEO_CAPTIONED = "video_captioned"
    VIDEO_VISUALED = "video_visualed"
    VIDEO_FRAME_PACKETED = "video_frame_packeted"
    VIDEO_FRAMED_HTML = "video_framed_html"
    VIDEO_VERIFIED = "video_verified"
    VIDEO_RENDERED = "video_rendered"


class CreditStatus(Enum):
    """定义生成任务的积分扣退状态"""
    NONE = "none"                        # 免费或非积分任务
    DEDUCTED = "deducted"                # 已预扣，任务执行中
    SETTLED = "settled"                  # 任务完成，已正式核销
    REFUNDED = "refunded"                # 任务失败/超时，已退还积分
    REFUND_SKIPPED = "refund_skipped"    # 跨过期重订周期，不退回新周期额度


class CreditChangeType(Enum):
    """定义积分流水变动类型"""
    TASK_DEDUCT = "task_deduct"          # 生成任务预扣
    TASK_REFUND = "task_refund"          # 生成任务失败/超时全额退还
    TASK_SETTLE_DIFF = "task_settle_diff"  # 生成任务完成差额退还
    SUB_GRANT = "sub_grant"              # 有效期内续订累加发放
    SUB_RESET_GRANT = "sub_reset_grant"  # 首订或过期重订重置发放
    MANUAL_ADJUST = "manual_adjust"      # 人工调账

class ModuleType(Enum):
    """定义系统支持的模块类型"""
    TTS = "tts"
    SOUND = "sound"
    COVER = "cover"
    VOCAL_ISOLATOR = "vocal_isolator"
    VOCAL_REMOVER = "vocal_remover"
    AUDIO_EXTRACTOR = "audio_extractor"
    TRANSCRIBE = "transcribe"
    VIDEO_INTENT = "video_intent"
    VIDEO_CREATE = "video_create"

    @classmethod
    def get_all_values(cls):
        return [member.value for member in cls]

    @classmethod
    def is_valid_module(cls, module: str) -> bool:
        return module in cls.get_all_values()

    def __str__(self):
        return self.value


class ActionType(Enum):
    """定义用户行为类型"""
    UNKNOWN = "unknown"
    PAYMODAL_UPGRADE = "paymodal-upgrade"
    PRICING_POP_LOGIN = "pricing-pop-login"
    PRICING_CHECKOUT_SUCCESS = "pricing-checkout-success"
    PRICING_CHECKOUT_FAILED = "pricing-checkout-failed"

    GOOGLE_SEARCH = "google-search"
    UPLOAD_AUDIO = "cover-upload-audio"
    RECORD_AUDIO = "cover-record-audio"

    COVER_SONG_GENERATE = "cover-song-generate"
    COVER_SONG_SAMPLE_GENERATE = "cover-song-sample-generate"
    COVER_SAMPLE_GENERATE = "cover-sample-generate"
    COVER_SONG_PLAY = "cover-song-play"
    COVER_SONG_GENPOP_LOGIN = "cover-song-genpop-login"
    COVER_SONG_GENPOP_SUBSCRIPT = "cover-song-genpop-subscript"
    COVER_SONG_DOWNLOAD_LOGIN = "cover-song-download-login"
    COVER_SONG_DOWNLOAD = "cover-song-download"
    COVER_SONG_DOWNPOP_SUBSCRIPT = "cover-song-downpop-subscript"
    COVER_SONG_EXHAUSTED_SUBSCRIPT = "cover-song-exhausted-subscript"

    TTS_GENERATE = "tts-generate"
    TTS_PLAY = "tts-play"
    TTS_GENPOP_LOGIN = "tts-genpop-login"
    TTS_GENPOP_SUBSCRIPT = "tts-genpop-subscript"
    TTS_DOWNLOAD_LOGIN = "tts-download-login"
    TTS_DOWNLOAD = "tts-download"
    TTS_DOWNPOP_SUBSCRIPT = "tts-downpop-subscript"
    TTS_EXHAUSTED_SUBSCRIPT = "tts-exhausted-subscript"

    SOUND_GENERATE = "sound-generate"
    SOUND_PLAY = "sound-play"
    SOUND_GENPOP_LOGIN = "sound-genpop-login"
    SOUND_GENPOP_SUBSCRIPT = "sound-genpop-subscript"
    SOUND_DOWNLOAD_LOGIN = "sound-download-login"
    SOUND_DOWNLOAD = "sound-download"
    SOUND_DOWNPOP_SUBSCRIPT = "sound-downpop-subscript"
    SOUND_EXHAUSTED_SUBSCRIPT = "sound-exhausted-subscript"

    VOCAL_EXTRACT = "vocal-extract"
    VOCAL_EXTRACT_LOGIN = "vocal-extract-login"
    VOCAL_EXTRACT_SUBSCRIPT = "vocal-extract-subscript"
    VOCAL_DOWNLOAD = "vocal-download"
    VOCAL_DOWNLOAD_LOGIN = "vocal-download-login"
    VOCAL_DOWNLOAD_SUBSCRIPT = "vocal-download-subscript"
    VOCAL_EXTRACT_DOWNLOAD = "vocal-extract-download"
    VOCAL_EXTRACT_DOWNLOAD_LOGIN = "vocal-extract-download-login"
    VOCAL_EXTRACT_DOWNLOAD_SUBSCRIPT = "vocal-extract-download-subscript"
    VOCAL_EXTRACT_UPLOAD = "vocal-extract-upload"
    VOCAL_EXTRACT_EXHAUSTED_SUBSCRIPT = "vocal-extract-exhausted-subscript"

    VOCAL_REMOVE = "vocal-remove"
    VOCAL_REMOVE_LOGIN = "vocal-remove-login"
    VOCAL_REMOVE_SUBSCRIPT = "vocal-remove-subscript"
    VOCAL_REMOVE_DOWNLOAD = "vocal-remove-download"
    VOCAL_REMOVE_DOWNLOAD_LOGIN = "vocal-remove-download-login"
    VOCAL_REMOVE_DOWNLOAD_SUBSCRIPT = "vocal-remove-download-subscript"
    VOCAL_REMOVE_UPLOAD = "vocal-remove-upload"
    VOCAL_REMOVE_EXHAUSTED_SUBSCRIPT = "vocal-remove-exhausted-subscript"

    AUDIO_EXTRACT = "audio-extract"
    AUDIO_EXTRACT_LOGIN = "audio-extract-login"
    AUDIO_EXTRACT_SUBSCRIPT = "audio-extract-subscript"
    AUDIO_DOWNLOAD = "audio-download"
    AUDIO_DOWNLOAD_LOGIN = "audio-download-login"
    AUDIO_DOWNLOAD_SUBSCRIPT = "audio-download-subscript"
    AUDIO_EXTRACT_UPLOAD = "audio-extract-upload"
    AUDIO_EXTRACT_EXHAUSTED_SUBSCRIPT = "audio-extract-exhausted-subscript"

    @classmethod
    def get_all_values(cls):
        return [member.value for member in cls]

    @classmethod
    def is_valid_action(cls, action: str) -> bool:
        return action in cls.get_all_values()

    def __str__(self):
        return self.value
