import json
import logging
import time
import hmac
import datetime
import ipaddress
import os
import random

from fastapi import Request
from config.comm_config import (
    get_white_list,
    get_limit_config,
    ALLOWED_DOMAINS,
    MIN_HTMLVIDEO_TEXT_LENGTH,
    MAX_HTMLVIDEO_TEXT_LENGTH,
)
from config.video_config import (
    VIDEO_ASPECTS,
    DEFAULT_VIDEO_ASPECT,
    VIDEO_ASPECT_RATIO_MAP,
    VIDEO_DURATIONS,
    DEFAULT_VIDEO_DURATION,
    VIDEO_SOURCES,
    DEFAULT_VIDEO_SOURCE,
    VIDEO_STYLES,
    DEFAULT_VIDEO_STYLE,
    VIDEO_MESSAGE_MAX_LENGTH,
    VIDEO_ANGLE_MAX_LENGTH,
    VIDEO_ARC_MAX_LENGTH,
    VIDEO_AUDIENCE_MAX_LENGTH,
    VIDEO_NAME_MAX_LENGTH,
    VIDEO_SUMMARY_MAX_LENGTH,
    VIDEO_CUSTOMIZATION_MAX_LENGTH,
    VIDEO_NOTES_MAX_LENGTH,
)
from utility.auth_session import authenticate_request
from utility.allused_voicemodels import get_common_model
from cmwk_common.credits_policy import normalize_domain
from cmwk_common.internal_auth import check_internal_auth, get_inapi_auth_token
from cmwk_common.module_enum import ModuleType, SubscriptionStatus, TaskStatus
from cmwk_common.ret_code import RetCode
from cmwk_common.task_payload import dispatch
from cmwk_common.util import gen_res_dict
from utility.use_strategy import can_use_service
from cmwk_common.userserver_producer import (
    extract_remaining_credits,
    fetch_generate_counts,
    fetch_userinfo,
    post_generate_add_detail,
)
from cmwk_common.userserver_worker import update_task_status
from utility.util import aiflow_hmac_signature

# 内部转写子调用账号（父任务已统一扣费，跳过用户登录鉴权与积分扣减）
VIDEO_TTS_TRANSCRIBE = "video_tts_transcribe"

# 常量定义
MAX_FREE_TRIES = 4
MAX_FILE_SIZE = 10 * 1024 * 1024  # 10MB

ALLOWED_AUDIO_TYPES = ['audio/webm', 'audio/mpeg', 'audio/wav', 'audio/x-wav', 'audio/mp3', 'audio/m4a', 'audio/x-m4a',  'audio/mp4', 'audio/flac', 'audio/aac', 'audio/ogg',  \
    'video/webm', 'video/mp4', 'video/mov', 'video/avi', 'video/wmv', 'video/flv', 'video/x-flv', 'video/mkv', 'video/webm', 'video/quicktime']
ALLOWED_FILE_EXTENSIONS = ['.mp3', '.wav',  '.m4a', '.flac', '.aac', '.ogg', '.mp4', '.mov', '.avi', '.wmv', '.flv', '.webm', '.mkv', '.quicktime']

def get_real_ip(request: Request):
    real_ip = ""
    if 'x-forwarded-for' in request.headers :
        real_ip = request.headers['x-forwarded-for']
    elif 'x-real-ip' in request.headers :
        real_ip = request.headers['x-real-ip']
    return real_ip

async def parse_json_body(request: Request, logger: logging.Logger = None):
    """解析 JSON body。空 body、非法 JSON 或非 JSON 对象返回 (None, err_dict)，成功返回 (dict, None)。"""
    try:
        body = await request.body()
        if not body or not body.strip():
            if logger:
                logger.warning(
                    f'empty request body path:{request.url.path} '
                    f'real_ip:{get_real_ip(request)} '
                    f'content_type:{request.headers.get("content-type")} '
                    f'content_length:{request.headers.get("content-length")}'
                )
            return None, gen_res_dict(1, 'empty request body')
        parsed = json.loads(body)
        if not isinstance(parsed, dict):
            if logger:
                logger.warning(
                    f'non-object json body path:{request.url.path} type:{type(parsed).__name__} '
                    f'real_ip:{get_real_ip(request)}'
                )
            return None, gen_res_dict(1, 'invalid json body: expected object')
        return parsed, None
    except (json.JSONDecodeError, UnicodeDecodeError) as e:
        if logger:
            logger.warning(
                f'invalid json body path:{request.url.path} err:{e} '
                f'real_ip:{get_real_ip(request)} '
                f'content_type:{request.headers.get("content-type")} '
                f'content_length:{request.headers.get("content-length")}'
            )
        return None, gen_res_dict(1, 'invalid json body')


def get_str(data: dict, key: str, default: str = "") -> str:
    """安全读取 JSON dict 中的字符串字段；None 返回 default，数字转 str，dict/list/bool 返回空串。"""
    if not isinstance(data, dict):
        return default
    val = data.get(key)
    if val is None:
        return default
    if isinstance(val, str):
        return val
    if isinstance(val, bool):
        return ""
    if isinstance(val, (int, float)):
        return str(val)
    return ""


_TRUSTED_INTERNAL_NETWORKS = (
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("::1/128"),
    ipaddress.ip_network("fc00::/7"),
)


def _is_private_or_loopback_ip(ip_str: str) -> bool:
    """仅匹配回环与 RFC1918/ULA 局域网网段（排除 100.64.0.0/10 CGNAT 与文档保留网段）。"""
    try:
        addr = ipaddress.ip_address(ip_str.strip())
        if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
            addr = addr.ipv4_mapped
        return any(addr in net for net in _TRUSTED_INTERNAL_NETWORKS)
    except ValueError:
        return False


def is_trusted_internal_request(
    request: Request | None,
    real_ip: str = "",
    logger: logging.Logger = None,
) -> bool:
    """校验内部免鉴权账号（如 VIDEO_TTS_TRANSCRIBE）调用方是否可信：
    1. 非 HTTP 直接调用（request is None，如单测）放行；
    2. 配置了 INAPI_AUTH_TOKEN 且请求携带有效 Authorization: Bearer <token> 放行；
    3. 来源链路全部为私网/回环 IP（局域网内部服务互调）放行；
    其余公网未授权请求一律拒绝。
    """
    if request is None:
        return True

    expected_token = get_inapi_auth_token()
    if expected_token and check_internal_auth(request, expected_token=expected_token, logger=logger) is None:
        return True

    if real_ip and real_ip.strip():
        hops = [part.strip() for part in real_ip.split(",") if part.strip()]
        return bool(hops) and all(_is_private_or_loopback_ip(hop) for hop in hops)

    client_host = getattr(getattr(request, "client", None), "host", "") or ""
    if client_host:
        return _is_private_or_loopback_ip(client_host)
    return False

def parse_uid(raw_uid) -> str:
    """将请求中的 uid 规范化为字符串（兼容 int / str / None；未传、空串或 0 统一为空串）。"""
    if raw_uid is None or raw_uid == 0 or raw_uid == "":
        return ""
    return str(raw_uid).strip()

def validate_request(
    logger: logging.Logger,
    real_ip: str,
    referer: str,
    reqid: str,
    email: str,
    today: str,
    userid: str | int,
    module: ModuleType = ModuleType.TTS,
    domain: str = "",
    request: Request = None,
    required_credits: int = 0,
) -> tuple[int, str, int, int, int]:
    """
    验证请求的合法性并决定本次请求应预扣的积分数。

    Args:
        request: FastAPI请求对象（caluma.ai 登录态校验需要读 cookie）
        reqid: 请求ID
        email: 用户邮箱
        today: 当前日期
        domain: 站点域名，传给 UserServer generatecounts
        required_credits: 预估的本次任务标准积分消耗额（启用积分站点有效）

    Returns:
        tuple[int, str, int, int, int]: (ret, msg, login, subscript, credits_cost)
        login 为 0|1；subscript 为 SubscriptionStatus 值，login==0 时恒为 SubscriptionStatus.UNSUBSCRIBED；
        credits_cost 为本次请求实际需要向 UserServer 预扣的积分数（游客/免费配额/内部调用恒为 0）。
    """
    ret = 0
    msg = "ok"
    login = 0
    subscript = SubscriptionStatus.UNSUBSCRIBED
    first_ip = real_ip.split(',')[0].strip() if real_ip else ""
    domain = normalize_domain(domain)
    required_credits = max(0, int(required_credits or 0))
    if domain not in ALLOWED_DOMAINS:
        ret = RetCode.ERROR
        msg = f'domain is invalid, reqid:{reqid}!'
        logger.warning(
            f'reqid:{reqid} ip:{real_ip} email:{email} userid:{userid} domain:{domain!r} '
            f'module:{module} ret:{ret} refer:{referer}, msg: {msg}'
        )
        return ret, msg, login, subscript, 0

    if domain == "caluma.ai":
        email = email.strip() if isinstance(email, str) else str(email or "").strip()
        if module == ModuleType.TRANSCRIBE and email == VIDEO_TTS_TRANSCRIBE:
            if not is_trusted_internal_request(request, real_ip, logger=logger):
                ret = RetCode.LOGIN_EXPIRED
                msg = RetCode.LOGIN_EXPIRED.default_msg
                logger.warning(
                    f'reqid:{reqid} ip:{real_ip} email:{email} userid:{userid} domain:{domain!r} '
                    f'module:{module} ret:{ret} untrusted internal transcribe caller rejected'
                )
                return ret, msg, 0, SubscriptionStatus.UNSUBSCRIBED, 0
            return RetCode.OK, RetCode.OK.default_msg, 0, SubscriptionStatus.UNSUBSCRIBED, 0

        if email:
            # 传入 email 时先验证登录态，避免未鉴权 email 触发计次或伪造身份
            session, reason = authenticate_request(request, domain, logger=logger)
            if session is None or session.email != email:
                # 登录已过期，请重新登录
                ret = RetCode.LOGIN_EXPIRED
                msg = RetCode.LOGIN_EXPIRED.default_msg
                logger.warning(
                    f'reqid:{reqid} ip:{real_ip} email:{email} userid:{userid} domain:{domain!r} '
                    f'module:{module} ret:{ret} reason:{reason}, msg: {msg}, session:{session}'
                )
                return ret, msg, 0, SubscriptionStatus.UNSUBSCRIBED, 0

            login = 1
            remaining_credits = None
            ret_ui, msg_ui, user_info = fetch_userinfo(logger, reqid, email, domain)
            if ret_ui == 0 and isinstance(user_info, dict):
                try:
                    subscript = int(user_info.get("user_subscript", SubscriptionStatus.UNSUBSCRIBED))
                except (TypeError, ValueError):
                    logger.warning(
                        f'reqid:{reqid} ip:{real_ip} email:{email} userid:{userid} domain:{domain!r} '
                        f'module:{module} parse user_subscript failed ret:{ret_ui} msg:{msg_ui}, user_info:{user_info}'
                    )
                    subscript = SubscriptionStatus.UNSUBSCRIBED
                remaining_credits = extract_remaining_credits(user_info)
            else:
                logger.warning(
                    f'reqid:{reqid} ip:{real_ip} email:{email} userid:{userid} domain:{domain!r} '
                    f'module:{module} fetch_userinfo failed ret:{ret_ui} msg:{msg_ui}'
                )

            # 订阅有效期内额度已耗尽（101）：不再回退免费次数，避免“剩0分免费用、剩少量分反而报错”的倒挂
            if subscript == SubscriptionStatus.LIMIT_EXCEEDED and required_credits > 0:
                ret = RetCode.SUBSCRIPTION_LIMIT_EXCEEDED
                msg = RetCode.SUBSCRIPTION_LIMIT_EXCEEDED.default_msg
                logger.warning(
                    f'reqid:{reqid} ip:{real_ip} email:{email} userid:{userid} domain:{domain!r} '
                    f'module:{module} subscript:{subscript} required_credits:{required_credits} ret:{ret} msg:{msg}'
                )
                return ret, msg, login, subscript, 0

            # 订阅有效（1）：纯走订阅积分池，预检余额不足则直接快速拦截
            if subscript == SubscriptionStatus.ACTIVE:
                if required_credits > 0 and remaining_credits is not None and remaining_credits < required_credits:
                    ret = RetCode.SUBSCRIPTION_LIMIT_EXCEEDED
                    msg = RetCode.SUBSCRIPTION_LIMIT_EXCEEDED.default_msg
                    logger.warning(
                        f'reqid:{reqid} ip:{real_ip} email:{email} userid:{userid} domain:{domain!r} '
                        f'module:{module} subscript:{subscript} remaining_credits:{remaining_credits} < '
                        f'required_credits:{required_credits} ret:{ret} msg:{msg}'
                    )
                    return ret, msg, login, subscript, 0
                return RetCode.OK, RetCode.OK.default_msg, login, subscript, required_credits

            # 从未订阅（0）或已过期（100）或查询失败：按登录免费额度校验，credits_cost 恒为 0
            day_count, month_count = fetch_generate_counts(logger, reqid, first_ip, email, userid, domain, module)
            logger.debug(f'11 reqid:{reqid} ip:{real_ip} email:{email} domain:{domain} day_count:{day_count} month_count:{month_count}')
            ret, msg = can_use_service(domain, module, True, day_count, month_count)
            if ret == RetCode.OK:
                return RetCode.OK, msg, login, subscript, 0

            if subscript == SubscriptionStatus.EXPIRED:
                # 订阅已过期
                ret = RetCode.SUBSCRIPTION_EXPIRED
                msg = RetCode.SUBSCRIPTION_EXPIRED.default_msg
            elif subscript == SubscriptionStatus.LIMIT_EXCEEDED:
                ret = RetCode.SUBSCRIPTION_LIMIT_EXCEEDED
                msg = RetCode.SUBSCRIPTION_LIMIT_EXCEEDED.default_msg

            logger.warning(
                f'reqid:{reqid} ip:{real_ip} email:{email} userid:{userid} domain:{domain!r} '
                f'module:{module} subscript:{subscript} day_count:{day_count} month_count:{month_count} '
                f'ret:{ret} reason:{reason}, msg: {msg}, session:{session}'
            )
            return ret, msg, login, subscript, 0

        # 未传入 email（游客）：按未登录额度校验，credits_cost 恒为 0
        day_count, month_count = fetch_generate_counts(logger, reqid, first_ip, "", userid, domain, module)
        logger.debug(f'11 reqid:{reqid} ip:{real_ip} email:{email} domain:{domain} day_count:{day_count} month_count:{month_count}')
        ret, msg = can_use_service(domain, module, False, day_count, month_count)
        if ret != RetCode.OK:
            logger.warning(
                f'reqid:{reqid} ip:{real_ip} userid:{userid} domain:{domain!r} '
                f'module:{module} day_count:{day_count} month_count:{month_count} '
                f'ret:{ret} msg: {msg}'
            )
        return ret, msg, login, subscript, 0
    else:
        ret = RetCode.ERROR
        msg = f'domain is unsupported, reqid:{reqid}!'
        logger.warning(
            f'reqid:{reqid} ip:{real_ip} email:{email} userid:{userid} domain:{domain!r} '
            f'module:{module} ret:{ret} refer:{referer}, msg: {msg}'
        )
        return ret, msg, login, subscript, 0


def submit_and_dispatch_task(
    logger: logging.Logger,
    *,
    reqid: str,
    first_ip: str,
    real_ip: str,
    email: str,
    uid: str,
    domain: str,
    module: ModuleType,
    task_cmd: str,
    task_req: str,
    credits_cost: int,
    task_sig,
    payload: dict,
) -> tuple[int, str, dict]:
    """向 UserServer 写入任务记录（含原子预扣）并派发 Celery 任务；若派发失败则立即标记失败触发退分。"""
    ret, msg, add_detail = post_generate_add_detail(
        logger, reqid, first_ip, email, uid, domain, real_ip, module,
        task_cmd=task_cmd, task_req=task_req, credits_cost=credits_cost,
    )
    if ret != RetCode.OK:
        logger.error(
            f'reqid:{reqid} domain:{domain} module:{module} task_cmd:{task_cmd} '
            f'first_ip:{first_ip} real_ip:{real_ip} uid:{uid} email:{email} '
            f'credits_cost:{credits_cost} post_generate_add failed ret:{ret} msg:{msg}'
        )
        return ret, msg, add_detail

    try:
        dispatch(task_sig, payload)
    except Exception as exc:
        err_msg = f'dispatch failed: {exc}'
        logger.error(
            f'reqid:{reqid} domain:{domain} module:{module} task_cmd:{task_cmd} '
            f'first_ip:{first_ip} real_ip:{real_ip} uid:{uid} email:{email} '
            f'credits_cost:{credits_cost} {err_msg}'
        )
        upd_ret, upd_msg = update_task_status(
            logger, reqid, domain, TaskStatus.FAILED, payload_msg=err_msg,
        )
        if upd_ret != 0:
            logger.critical(
                f'reqid:{reqid} domain:{domain} module:{module} task_cmd:{task_cmd} '
                f'uid:{uid} email:{email} credits_cost:{credits_cost} upd_ret:{upd_ret} '
                f'rollback update_task_status after dispatch failure also failed: {upd_msg}'
            )
        return RetCode.ERROR, err_msg, add_detail

    return RetCode.OK, RetCode.OK.default_msg, add_detail

def validate_signature(logger: logging.Logger, timestamp, signature, text, datetime, reqid, first_ip, real_ip, userid, email, module: ModuleType = ModuleType.TTS):
    """
    验证请求签名的有效性
    
    Args:
        logger: 日志记录器
        timestamp: 时间戳
        signature: 客户端提供的签名
        datetime: 格式化的日期时间
        reqid: 请求ID
        first_ip: 第一个IP地址
        real_ip: 真实IP地址
        userid: 用户ID
        email: 用户邮箱
        referer: 请求来源
        module: 模块类型
    Returns:
        tuple[int, str]: (错误码, 错误信息)。错误码为0表示验证通过
    """
    ret = 0
    msg = 'ok'
    
    try:
        timestamp = int(timestamp)
    except (TypeError, ValueError):
        timestamp = 0
    signature = signature if isinstance(signature, str) else ''
    text = text if isinstance(text, str) else str(text or '')
    if timestamp <= 0 or signature == '':
        ret = 1
        msg = f'validate_signature, timestamp:{timestamp} or signature:{signature} is invalid, reqid:{reqid}!'
        logger.warning(f'reqid:{reqid} ip:{real_ip} userid:{userid} email:{email} module:{module} ret:{ret}, msg: {msg}')
        return ret, msg
        
    current_time = int(time.time())  # UTC timestamp
    text_preview = text[:200] if isinstance(text, str) else text
    if abs(current_time - timestamp) > 3600:  # 运行相差1小时
        ret = 3 # 权限认证失败
        msg = f'Auth failed, please contact us!'
        logger.warning(
            f'validate_signature22 diff time:{abs(current_time - timestamp)}, {datetime} reqid:{reqid}, '
            f'first_ip:{first_ip}, real_ip:{real_ip}, userid:{userid}, email:{email}, module:{module}, ret:{ret}, '
            f'text:{text_preview!r}, Signature expired, current time:{current_time}, tstamp({timestamp})'
        )
        return ret, msg

    server_sign = aiflow_hmac_signature(text, timestamp, module)
    logger.debug(
        f'validate_signature33, {datetime} reqid:{reqid}, first_ip:{first_ip}, real_ip:{real_ip}, '
        f'userid:{userid}, email:{email}, module:{module}, text:{text_preview!r}, '
        f'server_sign:{server_sign}, signature:{signature}'
    )
    if not server_sign or not signature or not hmac.compare_digest(signature, server_sign):
        ret = 3 # 权限认证失败
        msg = f'Please contact us, auth failed!'
        logger.warning(
            f'validate_signature44, {datetime} reqid:{reqid}, first_ip:{first_ip}, real_ip:{real_ip}, '
            f'userid:{userid}, email:{email}, module:{module}, ret:{ret}, text:{text_preview!r}, '
            f'Invalid signature, timestamp:{timestamp}, client signature:{signature}, server signature:{server_sign}'
        )
        return ret, msg
    
    return ret, msg

def validate_text_length(text: str, max_length: int = 700, min_length: int = 0, reqid: str = "", logger: logging.Logger = None) -> tuple[int, str]:
    """
    验证文本长度是否超过限制
    
    Args:
        text: 要验证的文本
        max_length: 最大允许长度，默认700
        reqid: 请求ID，用于日志记录
        logger: 日志记录器，可选
    
    Returns:
        tuple[int, str]: (错误码, 错误信息)。错误码为0表示验证通过
    """
    ret = 0
    msg = 'ok'
    if not isinstance(text, str):
        if logger:
            logger.warning(f'reqid:{reqid}, text is not a string (type:{type(text).__name__})!')
        return 1, 'Text is invalid'
    textlen = len(text)
    if textlen < min_length:
        if logger:
            logger.warning(f'reqid:{reqid}, textlen:{textlen} is less than {min_length}, text:{text[:200]!r}!')
        ret = 1
        if min_length == 0:
            msg = f'Text is empty'
        else:
            msg = f'Text length is less than {min_length}'
        return ret, msg
    if textlen > max_length:
        if logger:
            logger.warning(f'reqid:{reqid}, textlen:{textlen} exceeds limit of {max_length}, text:{text[:200]!r}!')
        ret = 1
        msg = 'Text length exceeds characters limit'
        return ret, msg
    
    return ret, msg

ALLOWED_GENDER = ['male', 'female', 'duet']
def validate_gender(gender: str) -> bool:
    if gender in ALLOWED_GENDER:
        return True
    return False

def validate_audio_url(converturl: str, reqid: str, first_ip: str, email: str, today: str, datetime: str, logger: logging.Logger) -> tuple[int, str, dict]:
    ret = 0
    msg = 'ok'
    upfileinfo = {}

    if not isinstance(converturl, str) or not converturl.startswith('/uploads/'):
        ret = 1
        msg = f'Invalid converturl format: {converturl}, reqid:{reqid}'
        logger.warning(f'reqid:{reqid} ip:{first_ip} email:{email}, msg: {msg}')
        return ret, msg, upfileinfo

    relative_path = converturl.replace('/uploads/', './data/uploads/')
    logger.info(f'reqid:{reqid} relative_path:{relative_path}')

    # cm 与 处理分开，不在一台机器，文件存在的检查去掉。
    #if not os.path.exists(relative_path):
    #    ret = 1
    #    msg = f'Input audio file not found: {relative_path}, reqid:{reqid}'
    #    logger.warning(f'reqid:{reqid} ip:{first_ip} email:{email}, msg: {msg}')
    #    return ret, msg, upfileinfo

    path_parts = relative_path.split('/')
    if len(path_parts) != 5:
        ret = 1
        msg = f'Invalid converturl format: {converturl}, reqid:{reqid}'
        logger.warning(f'reqid:{reqid} ip:{first_ip} email:{email}, msg: {msg}')
        return ret, msg, upfileinfo

    update_str = path_parts[3]
    upload_filename = path_parts[4]

    parts = os.path.splitext(upload_filename)
    if len(parts) != 2:
        ret = 1
        msg = f'Invalid filename format: {upload_filename}'
        logger.error(f'reqid:{reqid} ip:{first_ip} email:{email} converturl:{converturl} msg:{msg}')
        return ret, msg, upfileinfo
    filename_without_ext = parts[0]
    file_ext = parts[1].lower()
    if file_ext not in ALLOWED_FILE_EXTENSIONS:
        ret = 1
        msg = f'Invalid file extension[{file_ext}]. Allowed extensions are: {", ".join(ALLOWED_FILE_EXTENSIONS)}, reqid:{reqid}'
        logger.warning(f'reqid:{reqid} ip:{first_ip} email:{email}, msg: {msg}')
        return ret, msg, upfileinfo
    # 将文件名按照下划线分割为三部分：时间、IP和随机数
    parts = filename_without_ext.split('_', 2)  # 最多分割2次，确保upname部分完整保留
    if len(parts) != 3:
        ret = 1
        msg = f'Invalid filename format: {filename_without_ext}'
        logger.error(f'reqid:{reqid} ip:{first_ip} email:{email} converturl:{converturl} msg:{msg}')
        return ret, msg, upfileinfo
    uploadtime, userip, randomnum = parts

    #示例：/uploads/2025-03-09/20250309122346_194.48.154.88_673.mp3
    # 针对samples文件，需要将update_str设置为samples_2025-03-09
    if update_str == 'samples':
        uploadtime = datetime
        update_str = f'samples_{today}'
        userip = f'{userip}-{first_ip}'
        random_number = random.randint(1, 1000)
        randomnum = f'{randomnum}{random_number}'
        filename_without_ext = f'{datetime}_{userip}_{randomnum}'

    upfileinfo['relative_path'] = relative_path  # 上传文件相对路径，上面的路径
    upfileinfo['update_str'] = update_str  # 上传日期字符串， 2025-02-22
    upfileinfo['upfilename_without_ext'] = filename_without_ext  # 上传文件名(不含扩展名)，202502221755042_83.229.17.48_lastnight-morgan-male
    upfileinfo['file_ext'] = file_ext  # 上传文件扩展名，mp3
    upfileinfo['uploadtime'] = uploadtime  # 上传时间+roundnum，202502221755042
    upfileinfo['userip'] = userip  # 上传者IP，83.229.17.48
    upfileinfo['randomnum'] = randomnum  # 上传随机数，673
    logger.debug(f'reqid:{reqid} validate_audio_url, upfileinfo:{upfileinfo}')

    return ret, msg, upfileinfo 

def validate_internal_tts_url(converturl: str, reqid: str, first_ip: str, email: str, today: str, datetime: str, logger: logging.Logger) -> tuple[int, str, dict]:
    ret = 0
    msg = 'ok'
    upfileinfo = {}

    if not isinstance(converturl, str) or not converturl.startswith('/outdt/'):
        ret = 1
        msg = f'Invalid converturl format: {converturl}, reqid:{reqid}'
        logger.warning(f'reqid:{reqid} ip:{first_ip} email:{email}, msg: {msg}')
        return ret, msg, upfileinfo

    relative_path = converturl.replace('/outdt/wavcl/', './data/tts/')
    logger.info(f'reqid:{reqid} relative_path:{relative_path}')

    # cm 与 处理分开，不在一台机器，文件存在的检查去掉。
    #if not os.path.exists(relative_path):
    #    ret = 1
    #    msg = f'Input audio file not found: {relative_path}, reqid:{reqid}'
    #    logger.warning(f'reqid:{reqid} ip:{first_ip} email:{email}, msg: {msg}')
    #    return ret, msg, upfileinfo

    # ./data/tts/2026-10-08/userclm-tts-default/gpt_wenqian-femalea_20261008110120_563.mp3
    path_parts = relative_path.split('/')
    if len(path_parts) != 6:
        ret = 1
        msg = f'Invalid converturl format: {converturl}, reqid:{reqid}'
        logger.warning(f'reqid:{reqid} ip:{first_ip} email:{email}, msg: {msg}')
        return ret, msg, upfileinfo

    update_str = path_parts[3]
    upload_filename = path_parts[5]

    parts = os.path.splitext(upload_filename)
    if len(parts) != 2:
        ret = 1
        msg = f'Invalid filename format: {upload_filename}'
        logger.error(f'reqid:{reqid} ip:{first_ip} email:{email} converturl:{converturl} msg:{msg}')
        return ret, msg, upfileinfo
    filename_without_ext = parts[0]
    file_ext = parts[1].lower()
    if file_ext not in ALLOWED_FILE_EXTENSIONS:
        ret = 1
        msg = f'Invalid file extension[{file_ext}]. Allowed extensions are: {", ".join(ALLOWED_FILE_EXTENSIONS)}, reqid:{reqid}'
        logger.warning(f'reqid:{reqid} ip:{first_ip} email:{email}, msg: {msg}')
        return ret, msg, upfileinfo

    upfileinfo['relative_path'] = relative_path  # 上传文件相对路径，上面的路径
    upfileinfo['update_str'] = update_str  # 上传日期字符串， 2025-02-22
    upfileinfo['upfilename_without_ext'] = filename_without_ext
    upfileinfo['file_ext'] = file_ext  # 上传文件扩展名，mp3
    logger.debug(f'reqid:{reqid} validate_internal_tts_url, converturl:{converturl}, upfileinfo:{upfileinfo}')

    return ret, msg, upfileinfo

def validate_video_intent_params(
    logger: logging.Logger,
    json_post_raw: dict,
    content: str,
    uri: str,
    reqid: str,
    first_ip: str,
    real_ip: str,
    uid,
    email: str,
    referer: str,
) -> tuple[int, str, dict]:
    """
        source 与前端 sourceFields 对齐：
            - article：校验 content 长度，sign_text = content
            - upload：校验 uri 非空，sign_text = uri（前端 uploadedUri）
    """
    ret = 0
    msg = 'ok'
    params = {}

    # 对应前端 sourceFields：article → content 签名；upload → uri(uploadedUri) 签名
    source = get_str(json_post_raw, "source", DEFAULT_VIDEO_SOURCE) or DEFAULT_VIDEO_SOURCE
    if source not in VIDEO_SOURCES:
        ret = 1
        msg = f'source is invalid, reqid:{reqid}!'
        logger.warning(f'reqid:{reqid} ip:{real_ip} uid:{uid} email:{email} msg:{msg} source:{source} referer:{referer}')
        return ret, msg, params

    if source == 'article':
        # 前端：content + 用正文签名，正文非空且长度合法才 ready
        ret, msg = validate_text_length(content, MAX_HTMLVIDEO_TEXT_LENGTH, MIN_HTMLVIDEO_TEXT_LENGTH, reqid, logger)
        if ret != 0:
            content_len = len(content) if isinstance(content, str) else -1
            logger.warning(
                f'reqid:{reqid}, first_ip:{first_ip}, real_ip:{real_ip}, uid:{uid}, '
                f'email:{email}, refer:{referer}, source:{source}, content length:{content_len} {msg}!'
            )
            return ret, msg, params
        sign_text = content
    elif source == 'upload':
        # 前端：uri = uploadedUri，用 uploadedUri 签名；已上传才 ready
        uri_clean = uri.strip() if isinstance(uri, str) else ""
        uri_parts = uri_clean.split('/')
        if (
            not uri_clean
            or not uri_clean.startswith('/uploads/')
            or '..' in uri_parts
            or '\x00' in uri_clean
        ):
            ret = 1
            msg = f'uri is invalid, reqid:{reqid}!'
            logger.warning(
                f'reqid:{reqid} ip:{real_ip} uid:{uid} email:{email} msg:{msg} '
                f'source:{source} uri:{uri!r} referer:{referer}'
            )
            return ret, msg, params
        sign_text = uri
    else:
        ret = 1
        msg = f'source is invalid, reqid:{reqid}!'
        logger.warning(f'reqid:{reqid} ip:{real_ip} uid:{uid} email:{email} msg:{msg} source:{source} referer:{referer}')
        return ret, msg, params

    params = {
        "source": source,
        "sign_text": sign_text,
    }
    return ret, msg, params

def validate_video_create_params(
    logger: logging.Logger,
    json_post_raw: dict,
    content: str,
    reqid: str,
    first_ip: str,
    real_ip: str,
    uid,
    email: str,
    referer: str,
) -> tuple[int, str, dict]:
    """
    校验 /api/video/create 的业务参数（aspect / duration / model / content / intent）。

    source / upload / uri 已在 /api/video/intent 处理，create 校验 content 与 intent 字段。
    签名字段用 message。
    content / message / angle / audience / name / summary 必填；arc / customization / notes 可选。

    Returns:
        tuple[int, str, dict]: (ret, msg, params)
        params 在校验通过时包含：
        aspect, aspect_ratio, duration, modelcat, modelname, model_entry,
        message, angle, arc, audience, name, summary, customization, notes, intent_taskid
    """
    params = {}

    if not isinstance(content, str) or len(content.strip()) == 0:
        ret = 1
        msg = f'content is empty, reqid:{reqid}!'
        logger.warning(
            f'reqid:{reqid} ip:{real_ip} uid:{uid} email:{email} msg:{msg} referer:{referer}'
        )
        return ret, msg, params

    aspect = get_str(json_post_raw, "aspect", DEFAULT_VIDEO_ASPECT) or DEFAULT_VIDEO_ASPECT
    if aspect not in VIDEO_ASPECTS:
        ret = 1
        msg = f'aspect is invalid, reqid:{reqid}!'
        logger.warning(f'reqid:{reqid} ip:{real_ip} uid:{uid} email:{email} msg:{msg} aspect:{aspect} referer:{referer}')
        return ret, msg, params
    aspect_ratio = VIDEO_ASPECT_RATIO_MAP[aspect]

    style = get_str(json_post_raw, "style", DEFAULT_VIDEO_STYLE) or DEFAULT_VIDEO_STYLE
    if style not in VIDEO_STYLES:
        ret = 1
        msg = f'style is invalid, reqid:{reqid}!'
        logger.warning(f'reqid:{reqid} ip:{real_ip} uid:{uid} email:{email} msg:{msg} style:{style} referer:{referer}')
        return ret, msg, params

    raw_duration = json_post_raw.get("duration", DEFAULT_VIDEO_DURATION)
    if raw_duration is None:
        raw_duration = DEFAULT_VIDEO_DURATION
    try:
        duration = int(raw_duration) if not isinstance(raw_duration, bool) else None
    except (TypeError, ValueError):
        duration = None
    if duration not in VIDEO_DURATIONS:
        ret = 1
        msg = f'duration is invalid, reqid:{reqid}!'
        logger.warning(
            f'reqid:{reqid} ip:{real_ip} uid:{uid} email:{email} msg:{msg} '
            f'duration:{json_post_raw.get("duration")} referer:{referer}'
        )
        return ret, msg, params

    modelcat = get_str(json_post_raw, "modelcat", '')
    modelname = get_str(json_post_raw, "modelname", '')
    model_entry = get_common_model(modelcat, modelname)
    if not model_entry:
        ret = 1
        msg = f'modelname:{modelname} is invalid, reqid:{reqid}!'
        logger.warning(
            f'reqid:{reqid} first_ip:{first_ip} real_ip:{real_ip} uid:{uid} email:{email} '
            f'modelcat:{modelcat}, modelname:{modelname}, msg:{msg}'
        )
        return ret, msg, params

    message = get_str(json_post_raw, "message", '').strip()
    if not (0 < len(message) < VIDEO_MESSAGE_MAX_LENGTH):
        ret = 1
        msg = f'message is invalid, reqid:{reqid}!'
        logger.warning(
            f'reqid:{reqid} ip:{real_ip} uid:{uid} email:{email} msg:{msg} '
            f'message_len:{len(message)} message:{message[:200]!r} referer:{referer}'
        )
        return ret, msg, params

    angle = get_str(json_post_raw, "angle", '').strip()
    if not (0 < len(angle) < VIDEO_ANGLE_MAX_LENGTH):
        ret = 1
        msg = f'angle is invalid, reqid:{reqid}!'
        logger.warning(
            f'reqid:{reqid} ip:{real_ip} uid:{uid} email:{email} msg:{msg} '
            f'angle_len:{len(angle)} angle:{angle[:200]!r} referer:{referer}'
        )
        return ret, msg, params

    arc = get_str(json_post_raw, "arc", '').strip()
    if len(arc) >= VIDEO_ARC_MAX_LENGTH:
        ret = 1
        msg = f'arc is invalid, reqid:{reqid}!'
        logger.warning(
            f'reqid:{reqid} ip:{real_ip} uid:{uid} email:{email} msg:{msg} '
            f'arc_len:{len(arc)} arc:{arc[:200]!r} referer:{referer}'
        )
        return ret, msg, params

    audience = get_str(json_post_raw, "audience", '').strip()
    if not (0 < len(audience) < VIDEO_AUDIENCE_MAX_LENGTH):
        ret = 1
        msg = f'audience is invalid, reqid:{reqid}!'
        logger.warning(
            f'reqid:{reqid} ip:{real_ip} uid:{uid} email:{email} msg:{msg} '
            f'audience_len:{len(audience)} audience:{audience[:200]!r} referer:{referer}'
        )
        return ret, msg, params

    name = get_str(json_post_raw, "name", '').strip()
    if not name:
        ret = 1
        msg = f'name is invalid, reqid:{reqid}!'
        logger.warning(
            f'reqid:{reqid} ip:{real_ip} uid:{uid} email:{email} msg:{msg} '
            f'name:{json_post_raw.get("name")!r} referer:{referer}'
        )
        return ret, msg, params
    if len(name) > VIDEO_NAME_MAX_LENGTH:
        logger.warning(
            f'reqid:{reqid} ip:{real_ip} uid:{uid} email:{email} '
            f'name truncated from {len(name)} to {VIDEO_NAME_MAX_LENGTH} referer:{referer}'
        )
        name = name[:VIDEO_NAME_MAX_LENGTH]

    summary = get_str(json_post_raw, "summary", '').strip()
    if not (0 < len(summary) < VIDEO_SUMMARY_MAX_LENGTH):
        ret = 1
        msg = f'summary is invalid, reqid:{reqid}!'
        logger.warning(
            f'reqid:{reqid} ip:{real_ip} uid:{uid} email:{email} msg:{msg} '
            f'summary_len:{len(summary)} summary:{summary[:200]!r} referer:{referer}'
        )
        return ret, msg, params

    customization = get_str(json_post_raw, "customization", '').strip()
    if len(customization) > VIDEO_CUSTOMIZATION_MAX_LENGTH:
        logger.warning(
            f'reqid:{reqid} ip:{real_ip} uid:{uid} email:{email} '
            f'customization truncated from {len(customization)} to {VIDEO_CUSTOMIZATION_MAX_LENGTH} referer:{referer}'
        )
        customization = customization[:VIDEO_CUSTOMIZATION_MAX_LENGTH]
    notes = get_str(json_post_raw, "notes", '').strip()
    if len(notes) > VIDEO_NOTES_MAX_LENGTH:
        logger.warning(
            f'reqid:{reqid} ip:{real_ip} uid:{uid} email:{email} '
            f'notes truncated from {len(notes)} to {VIDEO_NOTES_MAX_LENGTH} referer:{referer}'
        )
        notes = notes[:VIDEO_NOTES_MAX_LENGTH]

    intent_taskid = get_str(json_post_raw, "intent_taskid", "").strip()

    params = {
        "aspect": aspect,
        "aspect_ratio": aspect_ratio,
        "style": style,
        "duration": duration,
        "modelcat": modelcat,
        "modelname": modelname,
        "model_entry": model_entry,
        "message": message,
        "angle": angle,
        "arc": arc,
        "audience": audience,
        "name": name,
        "summary": summary,
        "customization": customization,
        "notes": notes,
        "intent_taskid": intent_taskid,
    }
    return 0, 'ok', params
