from dataclasses import dataclass
from typing import Optional

from cmwk_common.module_enum import ModuleType
from cmwk_common.ret_code import RetCode


@dataclass(frozen=True)
class QuotaRule:
    day_limit: Optional[int]
    month_limit: Optional[int]
    ret_code: RetCode
    msg: Optional[str] = None

    @property
    def message(self) -> str:
        return self.msg if self.msg is not None else self.ret_code.default_msg

    def is_exceeded(self, day_count: int, month_count: int) -> bool:
        if self.day_limit is not None and day_count >= self.day_limit:
            return True
        if self.month_limit is not None and month_count >= self.month_limit:
            return True
        return False


@dataclass(frozen=True)
class ModuleQuotaPolicy:
    logged_in: QuotaRule
    guest: QuotaRule

    def get_rule(self, is_login: bool) -> QuotaRule:
        return self.logged_in if is_login else self.guest


# caluma.ai 各模块使用配额策略
CALUMA_QUOTA_RULES: dict[ModuleType, ModuleQuotaPolicy] = {
    ModuleType.TTS: ModuleQuotaPolicy(
        logged_in=QuotaRule(day_limit=5, month_limit=10, ret_code=RetCode.FREE_LIMIT_EXCEEDED),
        guest=QuotaRule(day_limit=4, month_limit=8, ret_code=RetCode.LOGIN_REQUIRED),
    ),
    ModuleType.SOUND: ModuleQuotaPolicy(
        logged_in=QuotaRule(day_limit=5, month_limit=10, ret_code=RetCode.FREE_LIMIT_EXCEEDED),
        guest=QuotaRule(day_limit=4, month_limit=8, ret_code=RetCode.LOGIN_REQUIRED),
    ),
    ModuleType.VIDEO_INTENT: ModuleQuotaPolicy(
        logged_in=QuotaRule(day_limit=2, month_limit=4, ret_code=RetCode.FREE_LIMIT_EXCEEDED),
        guest=QuotaRule(day_limit=1, month_limit=3, ret_code=RetCode.LOGIN_REQUIRED),
    ),
    ModuleType.VIDEO_CREATE: ModuleQuotaPolicy(
        logged_in=QuotaRule(day_limit=1, month_limit=2, ret_code=RetCode.FREE_LIMIT_EXCEEDED),
        # 视频生成必须登录
        guest=QuotaRule(day_limit=0, month_limit=0, ret_code=RetCode.LOGIN_REQUIRED),
    ),
}


def can_use_service(domain: str, generate_module: ModuleType, is_login: bool, day_count: int, month_count: int) -> tuple[int, str]:
    if domain == "caluma.ai":
        return caluma_use_strategy(generate_module, is_login, day_count, month_count)
    # todo 其他域名的限制
    return RetCode.OK, RetCode.OK.default_msg


def caluma_use_strategy(generate_module: ModuleType, is_login: bool, day_count: int, month_count: int) -> tuple[int, str]:
    """
    验证用户是否可以继续使用服务
    Args:
        generate_module: 生成模块
        is_login: 是否登录
        day_count: 当天生成次数
        month_count: 当月生成次数
    Returns:
        tuple[int, str]: (错误码, 错误信息)，错误码定义见 RetCode
    """
    policy = CALUMA_QUOTA_RULES.get(generate_module)
    if policy is None:
        return RetCode.OK, RetCode.OK.default_msg

    rule = policy.get_rule(is_login)
    if rule.is_exceeded(day_count, month_count):
        return rule.ret_code, rule.message

    return RetCode.OK, RetCode.OK.default_msg