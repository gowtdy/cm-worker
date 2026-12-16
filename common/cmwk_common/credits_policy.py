# -*- coding: utf-8 -*-
"""多站点（Domain）积分定价策略与计算逻辑。

注意：新增启用积分的 domain（enabled=True）前，必须确认下游 caluma-userserver
已在 _CREDIT_DOMAIN_HANDLERS 中注册该 domain，否则 /inapi/generateadd 会返回 ret=1 拒单。
"""

from dataclasses import dataclass, field
import math
from typing import Mapping

from cmwk_common.module_enum import ModuleType


DOMAIN_ALIASES: Mapping[str, str] = {
    "www.caluma.ai": "caluma.ai",
    "www.mogofun.com": "mogofun.com",
    "www.aivoicelab.net": "aivoicelab.net",
}


def normalize_domain(domain: str | None) -> str:
    """规范化站点域名：去除首尾空白、转小写并归一常见子域名别名。"""
    cleaned = str(domain or "").strip().lower()
    return DOMAIN_ALIASES.get(cleaned, cleaned)


@dataclass(frozen=True)
class TtsCreditRule:
    chars_per_credit: int = 200
    min_credits: int = 1
    modelcat_multiplier: Mapping[str, float] = field(default_factory=dict)

    def estimate(self, text: str, modelcat: str = "") -> int:
        char_count = len(text or "")
        if char_count <= 0 or self.chars_per_credit <= 0:
            return 0
        base = max(
            self.min_credits,
            (char_count + self.chars_per_credit // 2) // self.chars_per_credit,
        )
        multiplier = self.modelcat_multiplier.get(modelcat, 1.0)
        return max(self.min_credits, int(round(base * multiplier)))


@dataclass(frozen=True)
class SoundCreditRule:
    credits_per_item: int = 3

    def estimate(self, num: int = 1, length: int = 15) -> int:
        safe_num = max(1, int(num or 1))
        return self.credits_per_item * safe_num


@dataclass(frozen=True)
class VideoCreateCreditRule:
    duration_credits_map: Mapping[int, int] = field(default_factory=dict)
    default_credits: int = 99
    min_credits: int = 99
    # 按实际生成时长结算的递增阶梯 ((上限秒数, 对应积分), ...)；可包含前端未暴露的中间分钟档（如 240s -> 249）
    settle_tiers: tuple[tuple[int, int], ...] = ()
    # 档位上限容差宽限（秒）：如 60s 档允许 <= 65s 仍按 60s 档结算，避免多出 1~2s 片尾静音导致不退差价
    tier_grace_s: float = 5.0

    def estimate(self, duration: int) -> int:
        return self.duration_credits_map.get(int(duration), self.default_credits)

    def resolve_settle_credits(
        self, actual_duration_s: float, target_duration: int | None = None
    ) -> int | None:
        """根据实际视频时长计算应核销积分；无需退差价（>= 预扣额）或时长无效时返回 None。"""
        if actual_duration_s is None or not math.isfinite(actual_duration_s) or actual_duration_s <= 0:
            return None
        tiers = self.settle_tiers or tuple(sorted(self.duration_credits_map.items()))
        if not tiers:
            return None

        tier_credits = tiers[-1][1]
        for upper_s, credits in tiers:
            if actual_duration_s <= upper_s + self.tier_grace_s:
                tier_credits = credits
                break
        tier_credits = max(self.min_credits, int(tier_credits))

        if target_duration is not None:
            estimated = self.estimate(target_duration)
            # 只退不补；无差额时返回 None，避免下游 /inapi/updatetask 无谓加锁用户行
            if tier_credits >= estimated:
                return None
        return tier_credits


@dataclass(frozen=True)
class DomainCreditsPolicy:
    """单个站点的积分计费策略。"""
    domain: str
    enabled: bool = True
    tts: TtsCreditRule = field(default_factory=TtsCreditRule)
    sound: SoundCreditRule = field(default_factory=SoundCreditRule)
    video_intent_credits: int = 1
    video_create: VideoCreateCreditRule = field(default_factory=VideoCreateCreditRule)
    fixed_module_credits: Mapping[ModuleType, int] = field(default_factory=dict)


DOMAIN_CREDITS_POLICIES: Mapping[str, DomainCreditsPolicy] = {
    "caluma.ai": DomainCreditsPolicy(
        domain="caluma.ai",
        enabled=True,
        tts=TtsCreditRule(chars_per_credit=200, min_credits=1),
        sound=SoundCreditRule(credits_per_item=3),
        video_intent_credits=1,
        video_create=VideoCreateCreditRule(
            duration_credits_map={
                30: 99,
                60: 99,
                120: 149,
                180: 199,
                300: 299,
            },
            default_credits=99,
            min_credits=99,
            settle_tiers=(
                (60, 99),
                (120, 149),
                (180, 199),
                (240, 249),
                (300, 299),
            ),
            tier_grace_s=5.0,
        ),
        fixed_module_credits={
            ModuleType.COVER: 0,
            ModuleType.VOCAL_ISOLATOR: 0,
            ModuleType.VOCAL_REMOVER: 0,
            ModuleType.AUDIO_EXTRACTOR: 0,
            ModuleType.TRANSCRIBE: 0,
        },
    ),
    # 对应 caluma-userserver 中尚未接入积分表结构的站点，显式关闭（恒返回 0）
    "mogofun.com": DomainCreditsPolicy(domain="mogofun.com", enabled=False),
    "aivoicelab.net": DomainCreditsPolicy(domain="aivoicelab.net", enabled=False),
}


def get_domain_credits_policy(domain: str) -> DomainCreditsPolicy:
    norm = normalize_domain(domain)
    policy = DOMAIN_CREDITS_POLICIES.get(norm)
    if policy is None:
        raise KeyError(f"No credits policy registered for domain: {norm!r}")
    return policy


def is_credits_enabled(domain: str) -> bool:
    norm = normalize_domain(domain)
    policy = DOMAIN_CREDITS_POLICIES.get(norm)
    return bool(policy and policy.enabled)


def estimate_tts_credits(domain: str, text: str, *, modelcat: str = "") -> int:
    policy = get_domain_credits_policy(domain)
    return policy.tts.estimate(text=text, modelcat=modelcat) if policy.enabled else 0


def estimate_sound_credits(domain: str, *, num: int = 1, length: int = 15) -> int:
    policy = get_domain_credits_policy(domain)
    return policy.sound.estimate(num=num, length=length) if policy.enabled else 0


def estimate_video_intent_credits(domain: str) -> int:
    policy = get_domain_credits_policy(domain)
    return policy.video_intent_credits if policy.enabled else 0


def estimate_video_credits(domain: str, duration: int) -> int:
    policy = get_domain_credits_policy(domain)
    return policy.video_create.estimate(duration=duration) if policy.enabled else 0


def resolve_video_settle_credits(
    domain: str, actual_duration_s: float, *, target_duration: int | None = None
) -> int | None:
    """计算视频按实际时长结算的目标积分；站点未开积分、时长无效或无需退差价时返回 None。"""
    norm = normalize_domain(domain)
    policy = DOMAIN_CREDITS_POLICIES.get(norm)
    if policy is None or not policy.enabled:
        return None
    return policy.video_create.resolve_settle_credits(
        actual_duration_s=actual_duration_s, target_duration=target_duration
    )


def estimate_fixed_module_credits(domain: str, module: ModuleType) -> int:
    policy = get_domain_credits_policy(domain)
    if not policy.enabled:
        return 0
    return int(policy.fixed_module_credits.get(module, 0))
