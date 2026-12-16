from enum import IntEnum


class RetCode(IntEnum):
    """接口统一返回码"""
    OK = 0                            # 成功，返回 task_id 后进入轮询
    ERROR = 1                         # 参数或业务错误，将 msg 提示给用户
    USER_NOT_FOUND = 2                # 用户不存在
    LOGIN_REQUIRED = 10               # 需要登录
    LOGIN_EXPIRED = 11                # 登录已失效，需重新登录
    FREE_LIMIT_EXCEEDED = 12          # 免费额度用完，弹出订阅弹窗
    SUBSCRIPTION_EXPIRED = 20         # 订阅已过期，弹出订阅弹窗并提示
    SUBSCRIPTION_LIMIT_EXCEEDED = 21  # 订阅额度用完，弹出订阅弹窗并提示

    @property
    def default_msg(self) -> str:
        return RET_CODE_MESSAGES.get(self, "")


RET_CODE_MESSAGES: dict[RetCode, str] = {
    RetCode.OK: "ok",
    RetCode.ERROR: "error",
    RetCode.USER_NOT_FOUND: "user not found",
    RetCode.LOGIN_REQUIRED: "Please login to continue!",
    RetCode.LOGIN_EXPIRED: "Login expired, please login again!",
    RetCode.FREE_LIMIT_EXCEEDED: "Free usage limit exceeded, please upgrade to a paid plan!",
    RetCode.SUBSCRIPTION_EXPIRED: "subscription expired",
    RetCode.SUBSCRIPTION_LIMIT_EXCEEDED: "subscription limit exceeded",
}
