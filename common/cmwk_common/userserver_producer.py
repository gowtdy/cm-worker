# -*- coding: utf-8 -*-
"""UserServer HTTP 客户端：generatecounts / generateadd / userinfo 等内部接口。"""

import logging
import os

import httpx

from cmwk_common.internal_auth import bearer_auth_header
from cmwk_common.module_enum import ModuleType

_GENERATECOUNTS_TIMEOUT_SEC = 3.0
_GENERATEADD_TIMEOUT_SEC = 3.0
_GENERATEADD_MAX_ATTEMPTS = 2
_USERINFO_TIMEOUT_SEC = 3.0


def extract_remaining_credits(info: dict | None) -> int | None:
    """从 userinfo 或 generateadd 响应中提取剩余可用积分；字段缺失时返回 None。"""
    if not isinstance(info, dict):
        return None
    if info.get("remaining_credits") is not None:
        try:
            return max(int(info["remaining_credits"]), 0)
        except (TypeError, ValueError):
            return None
    total = info.get("total_credits")
    used = info.get("used_credits", 0)
    if total is not None:
        try:
            return max(int(total) - int(used or 0), 0)
        except (TypeError, ValueError):
            return None
    return None


def _userserver_base_url(logger: logging.Logger, reqid: str, caller: str) -> str | None:
    host = os.environ.get("US_COMMON_USERSERVER_HOST", "").strip()
    port = os.environ.get("US_COMMON_USERSERVER_PORT", "").strip()
    if not host or not port:
        logger.error(f'reqid:{reqid} {caller} missing US_COMMON_USERSERVER_HOST or US_COMMON_USERSERVER_PORT')
        return None
    return f"http://{host}:{port}"


def fetch_generate_counts(
    logger: logging.Logger, reqid: str, first_ip: str, email: str, userid, domain: str, module: ModuleType,
) -> tuple[int, int]:
    """向 UserServer 查询当日/近30天生成次数。domain 为空、无 generate_type、或请求失败时返回 (0, 0)。"""
    generate_type = module.value if module is not None else None
    domain = domain.strip() if isinstance(domain, str) else str(domain or "").strip()
    if not domain or not generate_type:
        logger.warning(f'reqid:{reqid} skip generatecounts, domain:{domain!r} generate_type:{generate_type} module:{module}')
        return 0, 0

    base = _userserver_base_url(logger, reqid, "generatecounts")
    if not base:
        return 0, 0

    url = f"{base}/inapi/generatecounts"
    uid = "" if userid in (None, "", 0) else str(userid)
    payload = {
        "reqid": reqid,
        "firstip": first_ip or "",
        "email": email or "",
        "uid": uid,
        "domain": domain,
        "generate_type": generate_type,
    }
    try:
        response = httpx.post(
            url, json=payload, headers=bearer_auth_header(), timeout=_GENERATECOUNTS_TIMEOUT_SEC,
        )
        response.raise_for_status()
        parsed = response.json()
        if not isinstance(parsed, dict) or "day_count" not in parsed or "month_count" not in parsed:
            logger.error(f'reqid:{reqid} generatecounts bad response:{response.text[:500]}')
            return 0, 0
        return int(parsed["day_count"]), int(parsed["month_count"])
    except (httpx.HTTPError, TypeError, ValueError) as exc:
        logger.error(f'reqid:{reqid} generatecounts failed url:{url} err:{exc}')
        return 0, 0


def post_generate_add_detail(
    logger: logging.Logger,
    reqid: str,
    first_ip: str,
    email: str,
    userid,
    domain: str,
    allip_address: str,
    module: ModuleType = ModuleType.TTS,
    task_cmd: str = "",
    task_req: str = "",
    credits_cost: int = 0,
) -> tuple[int, str, dict]:
    """向 UserServer /inapi/generateadd 写入一条生成记录并透传响应详情。

    凭借服务端 uk_generate_taskid_domain 唯一索引幂等特性，在遇到瞬时网络传输/超时异常时
    使用同一 task_id 最多重试 1 次，避免服务端已扣费但上游未收到响应导致的积分悬空。
    失败只记日志，不抛异常。
    """
    generate_type = module.value
    domain = domain.strip() if isinstance(domain, str) else str(domain or "").strip()
    if not domain or not first_ip or generate_type is None:
        msg = f'firstip:{first_ip!r} or domain:{domain!r} is empty'
        logger.warning(
            f'reqid:{reqid} generateadd failed, {msg}, generate_type:{generate_type} module:{module}'
        )
        return 1, msg, {}

    base = _userserver_base_url(logger, reqid, "generateadd")
    if not base:
        msg = "generateadd failed"
        logger.error(
            f'reqid:{reqid} generateadd failed, msg:{msg}, '
            f'missing US_COMMON_USERSERVER_HOST or US_COMMON_USERSERVER_PORT'
        )
        return 1, msg, {}

    url = f"{base}/inapi/generateadd"
    uid = "" if userid in (None, "", 0) else str(userid)
    payload = {
        "reqid": reqid,
        "firstip": first_ip or "",
        "email": email or "",
        "uid": uid,
        "domain": domain,
        "allip_address": allip_address or "",
        "generate_type": generate_type,
        "task_id": reqid,
        "task_cmd": task_cmd or "",
        "task_req": task_req or "",
        "credits_cost": int(credits_cost or 0),
    }

    last_err = None
    for attempt in range(1, _GENERATEADD_MAX_ATTEMPTS + 1):
        try:
            response = httpx.post(
                url, json=payload, headers=bearer_auth_header(), timeout=_GENERATEADD_TIMEOUT_SEC,
            )
            response.raise_for_status()
            parsed = response.json()
            if not isinstance(parsed, dict) or "ret" not in parsed:
                logger.error(f'reqid:{reqid} domain:{domain} generateadd bad response:{response.text[:500]}')
                return 1, "generateadd bad response", {}
            ret = int(parsed.get("ret", 1))
            msg = str(parsed.get("msg") or ("ok" if ret == 0 else "generateadd failed"))
            if ret != 0:
                logger.warning(
                    f'reqid:{reqid} domain:{domain} generateadd rejected '
                    f'ret:{ret} msg:{msg} response:{response.text[:500]}'
                )
                return ret, msg, parsed
            return 0, msg, parsed
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            last_err = exc
            if attempt < _GENERATEADD_MAX_ATTEMPTS:
                logger.warning(
                    f'reqid:{reqid} domain:{domain} generateadd transient error '
                    f'(attempt {attempt}/{_GENERATEADD_MAX_ATTEMPTS}), retrying with same task_id: {exc}'
                )
                continue
        except (httpx.HTTPError, TypeError, ValueError) as exc:
            last_err = exc
            break

    msg = f'generateadd failed, url:{url} err:{last_err}'
    logger.error(f'reqid:{reqid} domain:{domain} {msg}')
    return 1, msg, {}


def post_generate_add(
    logger: logging.Logger,
    reqid: str,
    first_ip: str,
    email: str,
    userid,
    domain: str,
    allip_address: str,
    module: ModuleType = ModuleType.TTS,
    task_cmd: str = "",
    task_req: str = "",
    credits_cost: int = 0,
) -> tuple[int, str]:
    """向 UserServer /inapi/generateadd 写入一条生成记录；失败只记日志，不抛异常。"""
    ret, msg, _ = post_generate_add_detail(
        logger, reqid, first_ip, email, userid, domain, allip_address,
        module=module, task_cmd=task_cmd, task_req=task_req, credits_cost=credits_cost,
    )
    return ret, msg


def fetch_userinfo(
    logger: logging.Logger, reqid: str, email: str, domain: str,
) -> tuple[int, str, dict | None]:
    """向 UserServer /inapi/userinfo 查询用户订阅信息。

    ret 取值：
      0 - 成功
      1 - 参数错误 / 不支持的 domain / 查询异常
      2 - 用户不存在

    成功时 user_info 含 email / user_subscript / subscript_type /
    usable_firstday / usable_lastday；失败时为 None。

    user_subscript 取值（见 cmwk_common.module_enum.SubscriptionStatus）：
      0   (UNSUBSCRIBED)   - 未订阅（usable_lastday 为空）
      1   (ACTIVE)         - 订阅有效（usable_lastday >= 今天）
      100 (EXPIRED)        - 订阅已过期（usable_lastday 早于今天）
      101 (LIMIT_EXCEEDED) - 有效期内，额度已经用完
    """
    email = str(email or "").strip()
    domain = str(domain or "").strip()
    if not email or not domain:
        msg = f'email:{email!r} or domain:{domain!r} is empty'
        logger.warning(f'reqid:{reqid} userinfo failed, {msg}')
        return 1, msg, None

    base = _userserver_base_url(logger, reqid, "userinfo")
    if not base:
        return 1, "userinfo failed: missing userserver host/port", None

    url = f"{base}/inapi/userinfo"
    payload = {
        "reqid": reqid or "",
        "email": email,
        "domain": domain,
    }
    try:
        response = httpx.post(
            url, json=payload, headers=bearer_auth_header(), timeout=_USERINFO_TIMEOUT_SEC,
        )
        response.raise_for_status()
        parsed = response.json()
        if not isinstance(parsed, dict) or "ret" not in parsed:
            logger.error(f'reqid:{reqid} userinfo bad response:{response.text[:500]}')
            return 1, "userinfo bad response", None
        ret = int(parsed.get("ret", 1))
        msg = str(parsed.get("msg") or "")
        user_info = parsed.get("user_info") if ret == 0 else None
        if ret == 0 and not isinstance(user_info, dict):
            logger.error(f'reqid:{reqid} userinfo missing user_info:{response.text[:500]}')
            return 1, "userinfo missing user_info", None
        if ret != 0:
            logger.warning(f'reqid:{reqid} userinfo ret:{ret} msg:{msg} email:{email} domain:{domain}')
        return ret, msg or ("ok" if ret == 0 else "userinfo failed"), user_info
    except (httpx.HTTPError, TypeError, ValueError) as exc:
        logger.error(f'reqid:{reqid} userinfo failed url:{url} err:{exc}')
        return 1, f'userinfo failed, url:{url} err:{exc}', None
