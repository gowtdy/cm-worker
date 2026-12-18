"""USCM Server 接口列表（均为异步提交，结果由专门 check 接口查询）:

- POST /api/genaudio      -> tts_endpoint          | TTS 语音合成 (gpu_gen_tts / gpu_gen_indextts)
- POST /api/gensound      -> gensoundTask          | 音效生成 (gpu_gen_sound)
- POST /api/extractaudio  -> extractaudio_endpoint | 音频提取 (audio_extract)
- POST /api/cover         -> cover_endpoint        | AI 翻唱 (gpu_cover)
- POST /api/vocal         -> vocal_endpoint        | 人声分离/提取 (gpu_vocal)
- POST /api/instrument    -> instrument_endpoint   | 伴奏提取/去人声 (gpu_instrument)
- POST /api/video/intent  -> video_intent_endpoint | 视频意图识别 (video_intent)
- POST /api/video/create  -> create_video          | 视频生成 (video_create)
- POST /api/transcribe    -> transcribe_endpoint   | 语音转写 (transcribe_whisper)
"""

import os
import time
import logging
from logging.handlers import TimedRotatingFileHandler
import argparse
import random
import hmac
import hashlib
import datetime
import json
import yaml
import asyncio

from fastapi import FastAPI, Request, Query

from utility.util import gen_reqid, map_lang_abbrev
from cmwk_common.util import gen_res_dict
from utility.request_util import (
    get_real_ip, parse_json_body, get_str, parse_uid, is_trusted_internal_request,
    validate_request, validate_signature, validate_text_length,
    validate_gender, validate_audio_url, validate_internal_tts_url, validate_video_create_params,
    validate_video_intent_params, submit_and_dispatch_task, VIDEO_TTS_TRANSCRIBE,
)
from cmwk_common.module_enum import ModuleType
from cmwk_common.ret_code import RetCode
from cmwk_common.task_payload import build_payload
from cmwk_common.credits_policy import (
    normalize_domain,
    is_credits_enabled,
    estimate_tts_credits,
    estimate_sound_credits,
    estimate_video_intent_credits,
    estimate_video_credits,
    estimate_fixed_module_credits,
)
from utility.allused_voicemodels import register_allused_voicemodels, get_common_model
from utility.voice_settings import parse_emo_params, parse_speed_volume_params
from config.comm_config import DEFAULT_USER_FIRST_IP
from config.transcribe_routing import resolve_transcribe_engine

from tasks_interface import gpu_gen_tts, gpu_gen_indextts, gpu_gen_sound, audio_extract, gpu_cover, gpu_vocal, \
    gpu_instrument, transcribe_whisper, video_intent, video_create

app = FastAPI()

DATE_FORMAT = '%Y-%m-%d %H:%M:%S'
DAY_FORMAT = '%Y-%m-%d'
DEFAULT_FORMAT = "mp3"
sounds_output_dir = 'output'

logging.getLogger("multipart").setLevel(logging.INFO)
logging.getLogger("multipart.multipart").setLevel(logging.INFO)

log_dir = '/app/log'
os.makedirs(log_dir, exist_ok=True)
os.chmod(log_dir, 0o777)

LOG_FORMAT = "%(asctime)s-%(filename)s[line:%(lineno)d]-%(levelname)s: %(message)s"
_formatter = logging.Formatter(LOG_FORMAT, datefmt=DATE_FORMAT)

logger = logging.getLogger()
logger.setLevel(logging.INFO)

console_handler = logging.StreamHandler()
console_handler.setLevel(logging.INFO)
console_handler.setFormatter(_formatter)
logger.addHandler(console_handler)

app_handler = TimedRotatingFileHandler(
    os.path.join(log_dir, 'uscm_server.log'),
    when='midnight',
    backupCount=30,
    encoding='utf-8',
)
app_handler.suffix = "%Y-%m-%d.log"
app_handler.setLevel(logging.DEBUG)
app_handler.setFormatter(_formatter)
logger.addHandler(app_handler)

error_handler = TimedRotatingFileHandler(
    os.path.join(log_dir, 'uscm_server_error.log'),
    when='midnight',
    backupCount=30,
    encoding='utf-8',
)
error_handler.suffix = "%Y-%m-%d.log"
error_handler.setLevel(logging.ERROR)
error_handler.setFormatter(_formatter)
logger.addHandler(error_handler)

register_allused_voicemodels()

model = None
sample_rate = 32000
sample_size = 1920000

MAX_TTS_TEXT_LENGTH = 700
MAX_ENTTTS_TEXT_LENGTH = 400
MAX_SOUND_TEXT_LENGTH = 100
MAX_SOUND_NUM = 4

# for web api, 异步提交生成；结果由专门 check 接口查询
# ret 取值及含义:
#   0  - 成功，任务已提交（响应含 task_id）
#   1  - 参数/业务错误：文本为空或超长、签名字段缺失、domain 非法/不支持、
#        模型无效、index-tts 的 emo/speed/volume 参数非法、generateadd 失败等
#   3  - 签名鉴权失败：时间戳过期（>1h）或签名不匹配
#   10 - 需登录才能继续（caluma.ai 未登录且超出未登录免费额度）
#   11 - 登录态失效，需重新登录（email 与 session 不匹配）
#   12 - 免费额度用尽，需升级付费（已登录但超出免费次数）
#   20 - 订阅已过期
#   21 - 订阅额度已用完
@app.post("/api/genaudio")
async def tts_endpoint(request: Request):
    ret = RetCode.OK
    msg = 'ok'

    real_ip = get_real_ip(request)
    first_ip = real_ip.split(',')[0].strip() if real_ip else DEFAULT_USER_FIRST_IP
    # 获取HTTP请求的Referer
    referer = request.headers.get("Referer", "Not provided")

    json_post_raw, err = await parse_json_body(request, logger)
    if err is not None:
        return err
    
    # 验证签名
    timestamp = json_post_raw.get('tstamp', 0)
    signature = get_str(json_post_raw, 'snature', '')

    tm = time.time()
    uid = parse_uid(json_post_raw.get("uid"))
    reqid = gen_reqid(uid, tm)
    localtime = time.localtime(tm)
    today =  time.strftime(DAY_FORMAT, localtime)
    datetime = time.strftime("%Y%m%d_%H%M%S", localtime)
    
    email = get_str(json_post_raw, "email", '')
    domain = normalize_domain(get_str(json_post_raw, "domain", ''))
    output_format = get_str(json_post_raw, "output_format", DEFAULT_FORMAT) or DEFAULT_FORMAT
    modelcat = get_str(json_post_raw, "modelcat", '')

    text = get_str(json_post_raw, "text", '')
    # 验证文本长度
    ret, msg = validate_text_length(text, MAX_TTS_TEXT_LENGTH, 0, reqid, logger)
    if ret != RetCode.OK:
        logger.warning(
            f'tts, reqid:{reqid}, domain:{domain}, first_ip:{first_ip}, real_ip:{real_ip}, uid:{uid}, '
            f'email:{email}, refer:{referer}, textlen:{len(text)} {msg}!'
        )
        return gen_res_dict(ret, msg)
    
    ret, msg = validate_signature(logger, timestamp, signature, text, datetime, reqid, first_ip, real_ip, uid, email, ModuleType.TTS)
    if ret != RetCode.OK:
        logger.warning(f'tts, reqid:{reqid} domain:{domain} first_ip:{first_ip} real_ip:{real_ip} uid:{uid} email:{email} validate_signature failed: {msg}')
        return gen_res_dict(ret, msg)

    required_credits = estimate_tts_credits(domain, text, modelcat=modelcat) if is_credits_enabled(domain) else 0
    ret, msg, login, subscript, credits_cost = await asyncio.to_thread(
        validate_request,
        logger, real_ip, referer, reqid, email, today, uid, ModuleType.TTS, domain, request,
        required_credits=required_credits,
    )
    auth_info = {"islogin": login, "subscript": subscript}
    if ret != RetCode.OK:
        logger.info(
            f'tts, reqid:{reqid} domain:{domain} first_ip:{first_ip} real_ip:{real_ip} email:{email} uid:{uid} '
            f'islogin:{login} subscript:{subscript} required_credits:{required_credits} ret:{ret}, msg:{msg}'
        )
        return gen_res_dict(ret, msg, auth_info)

    modelname = get_str(json_post_raw, "modelname", '')
    modellang = get_str(json_post_raw, "modellang", 'english') or 'english'

    model_entry = get_common_model(modelcat, modelname)
    if not model_entry:
        ret = RetCode.ERROR
        msg = f'modelname:{modelname} is invalid, reqid:{reqid}!'
        logger.warning(f'reqid:{reqid} first_ip:{first_ip} real_ip:{real_ip} uid:{uid} email:{email} modelcat:{modelcat}, modelname:{modelname}, msg:{msg}')
        return gen_res_dict(ret, msg, auth_info)

    # 判断调用哪一个任务（来自 allused_voicemodels 字典）
    modellang = model_entry.get("modellang") or modellang
    tts_modeltype = model_entry.get("model_type") or "gsv"  # 默认 sovits；gsv 与 fish-speed 共用 task
    tts_modelversion = model_entry.get("model_typeversion") or ""
    logger.debug(
        f'reqid:{reqid} first_ip:{first_ip} real_ip:{real_ip} handle, '
        f'modellang:{modellang} model_type:{tts_modeltype} model_typeversion:{tts_modelversion}'
    )
    emo_type, emo_alpha, speed, volume_db = 'default', 1.0, 1.0, 0.0
    if tts_modeltype == "index-tts":
        ok, emo_type, emo_alpha, emo_err = parse_emo_params(json_post_raw, logger)
        if not ok:
            logger.warning(
                f'tts, reqid:{reqid} domain:{domain} first_ip:{first_ip} real_ip:{real_ip} '
                f'uid:{uid} email:{email} modelname:{modelname} parse_emo_params failed: {emo_err}'
            )
            return gen_res_dict(RetCode.ERROR, emo_err, auth_info)
        ok2, speed, volume_db, sv_err = parse_speed_volume_params(json_post_raw, logger)
        if not ok2:
            logger.warning(
                f'tts, reqid:{reqid} domain:{domain} first_ip:{first_ip} real_ip:{real_ip} '
                f'uid:{uid} email:{email} modelname:{modelname} parse_speed_volume_params failed: {sv_err}'
            )
            return gen_res_dict(RetCode.ERROR, sv_err, auth_info)

    task_cmd = '/api/genaudio'
    if tts_modeltype == "index-tts":
        payload = build_payload(
            reqid, uid, email, domain,
            modelname=modelname, text=text, modelcat=modelcat,
            output_format=output_format, modellang=modellang,
            emo_type=emo_type, emo_alpha=emo_alpha, speed=speed, volume_db=volume_db,
        )
        task_sig = gpu_gen_indextts
    else:
        modellang = map_lang_abbrev(modellang, modellang)
        payload = build_payload(
            reqid, uid, email, domain,
            modelname=modelname, text=text, modelcat=modelcat,
            output_format=output_format, modellang=modellang,
        )
        task_sig = gpu_gen_tts
    task_req = json.dumps(payload, ensure_ascii=False)
    ret, msg, _ = await asyncio.to_thread(
        submit_and_dispatch_task,
        logger,
        reqid=reqid, first_ip=first_ip, real_ip=real_ip, email=email, uid=uid,
        domain=domain, module=ModuleType.TTS, task_cmd=task_cmd, task_req=task_req,
        credits_cost=credits_cost, task_sig=task_sig, payload=payload,
    )
    if ret != RetCode.OK:
        return gen_res_dict(ret, msg, auth_info)

    endtm = time.time()
    cost = int(endtm - tm)

    res = {
        "ret": RetCode.OK,
        "msg": RetCode.OK.default_msg,
        "task_id": reqid,
        "islogin": login,
        "subscript": subscript,
        "credits_cost": credits_cost,
    }
    
    logger.info(
        f'tts, reqid:{reqid}, domain:{domain}, islogin:{login}, subscript:{subscript}, credits_cost:{credits_cost}, '
        f'first_ip:{first_ip}, real_ip:{real_ip}, uid:{uid}, email:{email}, '
        f'modelcat:{modelcat}, modelname:{modelname}, model_type:{tts_modeltype}, modellang:{modellang}, '
        f'cost:{cost}, refer:{referer}, ret:{ret}'
    )
    return res

# for web api, 异步提交生成；结果由专门 check 接口查询
@app.post("/api/gensound")
async def gensoundTask(request: Request):
    ret = RetCode.OK
    msg = 'ok'

    real_ip = get_real_ip(request)
    first_ip = real_ip.split(',')[0].strip() if real_ip else DEFAULT_USER_FIRST_IP
    # 获取HTTP请求的Referer
    referer = request.headers.get("Referer", "Not provided")

    json_post_raw, err = await parse_json_body(request, logger)
    if err is not None:
        return err

    # 验证签名
    timestamp = json_post_raw.get('tstamp', 0)
    signature = get_str(json_post_raw, 'snature', '')

    tm = time.time()
    uid = parse_uid(json_post_raw.get("uid"))
    reqid = gen_reqid(uid, tm)
    localtime = time.localtime(tm)
    today =  time.strftime(DAY_FORMAT, localtime)
    datetime = time.strftime("%Y%m%d_%H%M%S", localtime)

    email = get_str(json_post_raw, "email", '')
    domain = normalize_domain(get_str(json_post_raw, "domain", ''))
    text = get_str(json_post_raw, "text", '')
    length = json_post_raw.get("length", 15)
    num = json_post_raw.get("num", 1)
    try:
        length = int(length)
    except (TypeError, ValueError):
        length = 15
    try:
        num = int(num)
    except (TypeError, ValueError):
        num = 1
    if num < 1 or num > MAX_SOUND_NUM:
        msg = f'num:{num} is invalid (must be 1..{MAX_SOUND_NUM}), reqid:{reqid}!'
        logger.warning(f'reqid:{reqid} domain:{domain} ip:{real_ip} uid:{uid} email:{email} msg:{msg}')
        return gen_res_dict(RetCode.ERROR, msg)

    # 验证文本长度
    ret, msg = validate_text_length(text, MAX_SOUND_TEXT_LENGTH, 0, reqid, logger)
    if ret != RetCode.OK:
        logger.warning(
            f'gensound, reqid:{reqid}, domain:{domain}, first_ip:{first_ip}, real_ip:{real_ip}, uid:{uid}, '
            f'email:{email}, refer:{referer}, textlen:{len(text)}, length:{length}, num:{num} {msg}!'
        )
        return gen_res_dict(ret, msg)

    ret, msg = validate_signature(logger, timestamp, signature, text, datetime, reqid, first_ip, real_ip, uid, email, ModuleType.SOUND)
    if ret != RetCode.OK:
        logger.warning(f'gensound, reqid:{reqid} domain:{domain} first_ip:{first_ip} real_ip:{real_ip} uid:{uid} email:{email} validate_signature failed: {msg}')
        return gen_res_dict(ret, msg)

    required_credits = estimate_sound_credits(domain, num=num, length=length) if is_credits_enabled(domain) else 0
    ret, msg, login, subscript, credits_cost = await asyncio.to_thread(
        validate_request,
        logger, real_ip, referer, reqid, email, today, uid, ModuleType.SOUND, domain, request,
        required_credits=required_credits,
    )
    auth_info = {"islogin": login, "subscript": subscript}
    if ret != RetCode.OK:
        logger.info(
            f'gensound, reqid:{reqid} domain:{domain} first_ip:{first_ip} real_ip:{real_ip} email:{email} uid:{uid} '
            f'islogin:{login} subscript:{subscript} required_credits:{required_credits} ret:{ret}, msg:{msg}'
        )
        return gen_res_dict(ret, msg, auth_info)

    task_cmd = '/api/gensound'
    payload = build_payload(reqid, uid, email, domain, text=text, length=length, num=num)
    task_req = json.dumps(payload, ensure_ascii=False)
    ret, msg, _ = await asyncio.to_thread(
        submit_and_dispatch_task,
        logger,
        reqid=reqid, first_ip=first_ip, real_ip=real_ip, email=email, uid=uid,
        domain=domain, module=ModuleType.SOUND, task_cmd=task_cmd, task_req=task_req,
        credits_cost=credits_cost, task_sig=gpu_gen_sound, payload=payload,
    )
    if ret != RetCode.OK:
        return gen_res_dict(ret, msg, auth_info)

    endtm = time.time()
    cost = int(endtm - tm)

    res = {
        "ret": RetCode.OK,
        "msg": RetCode.OK.default_msg,
        "task_id": reqid,
        "islogin": login,
        "subscript": subscript,
        "credits_cost": credits_cost,
    }

    logger.info(
        f'gensound, reqid:{reqid}, domain:{domain}, islogin:{login}, subscript:{subscript}, credits_cost:{credits_cost}, '
        f'first_ip:{first_ip}, real_ip:{real_ip}, uid:{uid}, email:{email}, length:{length}, num:{num}, '
        f'cost:{cost}, refer:{referer}, ret:{ret}'
    )
    return res

@app.post("/api/extractaudio")
async def extractaudio_endpoint(request: Request):
    ret = RetCode.OK
    msg = 'ok'
    task_cmd = '/api/extractaudio'

    real_ip = get_real_ip(request)
    first_ip = real_ip.split(',')[0].strip() if real_ip else DEFAULT_USER_FIRST_IP
    # 获取HTTP请求的Referer
    referer = request.headers.get("Referer", "Not provided")

    json_post_raw, err = await parse_json_body(request, logger)
    if err is not None:
        return err

    timestamp = json_post_raw.get('tstamp', 0)
    signature = get_str(json_post_raw, 'snature', '')

    tm = time.time()
    uid = parse_uid(json_post_raw.get("uid"))
    reqid = gen_reqid(uid, tm)
    localtime = time.localtime(tm)
    today = time.strftime(DAY_FORMAT, localtime)
    datetime = time.strftime("%Y%m%d_%H%M%S", localtime)

    email = get_str(json_post_raw, "email", '')
    domain = normalize_domain(get_str(json_post_raw, "domain", ''))
    upurl = get_str(json_post_raw, "upurl", '')

    if len(upurl.strip()) == 0:
        ret = RetCode.ERROR
        msg = f'upurl is invalid, reqid:{reqid}!'
        logger.warning(f'extractaudio, reqid:{reqid} domain:{domain} ip:{real_ip} uid:{uid} email:{email} msg:{msg} upurl:{upurl} referer:{referer}')
        return gen_res_dict(ret, msg)

    # 验证音频URL
    ret, msg, upfileinfo = validate_audio_url(upurl, reqid, first_ip, email, today, datetime, logger)
    if ret != RetCode.OK:
        logger.warning(f'extractaudio, reqid:{reqid} domain:{domain} real_ip:{real_ip} uid:{uid} email:{email} validate_audio_url failed: {msg}')
        return gen_res_dict(ret, msg)

    ret, msg = validate_signature(logger, timestamp, signature, upurl, datetime, reqid, first_ip, real_ip, uid, email, ModuleType.AUDIO_EXTRACTOR)
    if ret != RetCode.OK:
        logger.warning(f'extractaudio, reqid:{reqid} domain:{domain} first_ip:{first_ip} real_ip:{real_ip} uid:{uid} email:{email} validate_signature failed: {msg}')
        return gen_res_dict(ret, msg)

    required_credits = estimate_fixed_module_credits(domain, ModuleType.AUDIO_EXTRACTOR) if is_credits_enabled(domain) else 0
    ret, msg, login, subscript, credits_cost = await asyncio.to_thread(
        validate_request,
        logger, real_ip, referer, reqid, email, today, uid, ModuleType.AUDIO_EXTRACTOR, domain, request,
        required_credits=required_credits,
    )
    auth_info = {"islogin": login, "subscript": subscript}
    if ret != RetCode.OK:
        logger.info(
            f'extractaudio, reqid:{reqid} domain:{domain} first_ip:{first_ip} real_ip:{real_ip} email:{email} uid:{uid} '
            f'islogin:{login} subscript:{subscript} required_credits:{required_credits} ret:{ret}, msg:{msg}'
        )
        return gen_res_dict(ret, msg, auth_info)

    payload = build_payload(reqid, uid, email, domain, upfileinfo=upfileinfo)
    task_req = json.dumps(payload, ensure_ascii=False)
    ret, msg, _ = await asyncio.to_thread(
        submit_and_dispatch_task,
        logger,
        reqid=reqid, first_ip=first_ip, real_ip=real_ip, email=email, uid=uid,
        domain=domain, module=ModuleType.AUDIO_EXTRACTOR, task_cmd=task_cmd, task_req=task_req,
        credits_cost=credits_cost, task_sig=audio_extract, payload=payload,
    )
    if ret != RetCode.OK:
        return gen_res_dict(ret, msg, auth_info)

    endtm = time.time()
    cost = int(endtm - tm)

    res = {
        "ret": RetCode.OK,
        "msg": RetCode.OK.default_msg,
        "task_id": reqid,
        "islogin": login,
        "subscript": subscript,
        "credits_cost": credits_cost,
    }

    logger.info(
        f'extractaudio, reqid:{reqid}, domain:{domain}, islogin:{login}, subscript:{subscript}, credits_cost:{credits_cost}, '
        f'first_ip:{first_ip}, real_ip:{real_ip}, uid:{uid}, email:{email}, cost:{cost}, refer:{referer}, upurl:{upurl}, '
        f'ret:{ret}'
    )
    return res

@app.post("/api/cover")
async def cover_endpoint(request: Request):
    ret = RetCode.OK
    msg = 'ok'
    task_cmd = '/api/cover'

    real_ip = get_real_ip(request)
    first_ip = real_ip.split(',')[0].strip() if real_ip else DEFAULT_USER_FIRST_IP
    # 获取HTTP请求的Referer
    referer = request.headers.get("Referer", "Not provided")

    json_post_raw, err = await parse_json_body(request, logger)
    if err is not None:
        return err

    timestamp = json_post_raw.get('tstamp', 0)
    signature = get_str(json_post_raw, 'snature', '')

    tm = time.time()
    uid = parse_uid(json_post_raw.get("uid"))
    reqid = gen_reqid(uid, tm)
    localtime = time.localtime(tm)
    today = time.strftime(DAY_FORMAT, localtime)
    datetime = time.strftime("%Y%m%d_%H%M%S", localtime)

    email = get_str(json_post_raw, "email", '')
    domain = normalize_domain(get_str(json_post_raw, "domain", ''))
    modelname = get_str(json_post_raw, "modelname", '')
    modelcat = get_str(json_post_raw, "modelcat", '')
    modelgender = get_str(json_post_raw, "modelgender", '').lower()
    lang = get_str(json_post_raw, "lang", 'english') or 'english'
    converturl = get_str(json_post_raw, "converturl", '')
    upgender = get_str(json_post_raw, "upgender", '').lower()

    if not validate_gender(upgender) or not validate_gender(modelgender):
        ret = RetCode.ERROR
        msg = f'upgender:{upgender} or modelgender:{modelgender} is invalid, reqid:{reqid}!'
        logger.warning(f'cover, reqid:{reqid} domain:{domain} ip:{real_ip} uid:{uid} email:{email}, msg: {msg}')
        return gen_res_dict(ret, msg)

    if (len(modelname.strip()) == 0 or len(modelcat.strip()) == 0 or len(lang.strip()) == 0 or len(converturl.strip()) == 0):
        ret = RetCode.ERROR
        msg = f'modelname:{modelname} or modelcat:{modelcat} or lang:{lang} or converturl:{converturl} is invalid, reqid:{reqid}!'
        logger.warning(f'cover, reqid:{reqid} domain:{domain} ip:{real_ip} uid:{uid} email:{email}, msg: {msg}')
        return gen_res_dict(ret, msg)

    # 验证音频URL
    ret, msg, upfileinfo = validate_audio_url(converturl, reqid, first_ip, email, today, datetime, logger)
    if ret != RetCode.OK:
        logger.warning(f'cover, reqid:{reqid} domain:{domain} real_ip:{real_ip} uid:{uid} email:{email} validate_audio_url failed: {msg}')
        return gen_res_dict(ret, msg)

    ret, msg = validate_signature(logger, timestamp, signature, converturl, datetime, reqid, first_ip, real_ip, uid, email, ModuleType.COVER)
    if ret != RetCode.OK:
        logger.warning(f'cover, reqid:{reqid} domain:{domain} real_ip:{real_ip} uid:{uid} email:{email} validate_signature failed: {msg}')
        return gen_res_dict(ret, msg)

    required_credits = estimate_fixed_module_credits(domain, ModuleType.COVER) if is_credits_enabled(domain) else 0
    ret, msg, login, subscript, credits_cost = await asyncio.to_thread(
        validate_request,
        logger, real_ip, referer, reqid, email, today, uid, ModuleType.COVER, domain, request,
        required_credits=required_credits,
    )
    auth_info = {"islogin": login, "subscript": subscript}
    if ret != RetCode.OK:
        logger.info(
            f'cover, reqid:{reqid} domain:{domain} first_ip:{first_ip} real_ip:{real_ip} uid:{uid} email:{email} '
            f'islogin:{login} subscript:{subscript} required_credits:{required_credits} ret:{ret}, msg:{msg}'
        )
        return gen_res_dict(ret, msg, auth_info)

    payload = build_payload(
        reqid, uid, email, domain,
        modelcat=modelcat, modelname=modelname, modelgender=modelgender,
        upfileinfo=upfileinfo, upgender=upgender, lang=lang,
    )
    task_req = json.dumps(payload, ensure_ascii=False)
    ret, msg, _ = await asyncio.to_thread(
        submit_and_dispatch_task,
        logger,
        reqid=reqid, first_ip=first_ip, real_ip=real_ip, email=email, uid=uid,
        domain=domain, module=ModuleType.COVER, task_cmd=task_cmd, task_req=task_req,
        credits_cost=credits_cost, task_sig=gpu_cover, payload=payload,
    )
    if ret != RetCode.OK:
        return gen_res_dict(ret, msg, auth_info)

    res = {
        "ret": RetCode.OK,
        "msg": RetCode.OK.default_msg,
        "task_id": reqid,
        "islogin": login,
        "subscript": subscript,
        "credits_cost": credits_cost,
    }

    logger.info(
        f'cover, reqid:{reqid}, domain:{domain}, islogin:{login}, subscript:{subscript}, credits_cost:{credits_cost}, '
        f'first_ip:{first_ip}, real_ip:{real_ip}, uid:{uid}, modelcat:{modelcat}, lang:{lang}, email:{email}, '
        f'modelname:{modelname}, refer:{referer}, ret:{ret}'
    )
    return res

@app.post("/api/vocal")
async def vocal_endpoint(request: Request):
    ret = RetCode.OK
    msg = 'ok'
    task_cmd = '/api/vocal'

    real_ip = get_real_ip(request)
    first_ip = real_ip.split(',')[0].strip() if real_ip else DEFAULT_USER_FIRST_IP
    # 获取HTTP请求的Referer
    referer = request.headers.get("Referer", "Not provided")

    json_post_raw, err = await parse_json_body(request, logger)
    if err is not None:
        return err

    timestamp = json_post_raw.get('tstamp', 0)
    signature = get_str(json_post_raw, 'snature', '')

    tm = time.time()
    uid = parse_uid(json_post_raw.get("uid"))
    reqid = gen_reqid(uid, tm)
    localtime = time.localtime(tm)
    today = time.strftime(DAY_FORMAT, localtime)
    datetime = time.strftime("%Y%m%d_%H%M%S", localtime)

    email = get_str(json_post_raw, "email", '')
    domain = normalize_domain(get_str(json_post_raw, "domain", ''))
    upurl = get_str(json_post_raw, "upurl", '')

    if len(upurl.strip()) == 0:
        ret = RetCode.ERROR
        msg = f'upurl is invalid, reqid:{reqid}!'
        logger.warning(f'vocal, reqid:{reqid} domain:{domain} ip:{real_ip} uid:{uid} email:{email} msg:{msg} upurl:{upurl} referer:{referer}')
        return gen_res_dict(ret, msg)

    # 验证音频URL
    ret, msg, upfileinfo = validate_audio_url(upurl, reqid, first_ip, email, today, datetime, logger)
    if ret != RetCode.OK:
        logger.warning(f'vocal, reqid:{reqid} domain:{domain} real_ip:{real_ip} uid:{uid} email:{email} validate_audio_url failed: {msg}')
        return gen_res_dict(ret, msg)

    ret, msg = validate_signature(logger, timestamp, signature, upurl, datetime, reqid, first_ip, real_ip, uid, email, ModuleType.VOCAL_ISOLATOR)
    if ret != RetCode.OK:
        logger.warning(f'vocal, reqid:{reqid} domain:{domain} real_ip:{real_ip} uid:{uid} email:{email} validate_signature failed: {msg}')
        return gen_res_dict(ret, msg)

    required_credits = estimate_fixed_module_credits(domain, ModuleType.VOCAL_ISOLATOR) if is_credits_enabled(domain) else 0
    ret, msg, login, subscript, credits_cost = await asyncio.to_thread(
        validate_request,
        logger, real_ip, referer, reqid, email, today, uid, ModuleType.VOCAL_ISOLATOR, domain, request,
        required_credits=required_credits,
    )
    auth_info = {"islogin": login, "subscript": subscript}
    if ret != RetCode.OK:
        logger.info(
            f'vocal, reqid:{reqid} domain:{domain} first_ip:{first_ip} real_ip:{real_ip} uid:{uid} email:{email} '
            f'islogin:{login} subscript:{subscript} required_credits:{required_credits} ret:{ret}, msg:{msg}'
        )
        return gen_res_dict(ret, msg, auth_info)

    payload = build_payload(reqid, uid, email, domain, upfileinfo=upfileinfo)
    task_req = json.dumps(payload, ensure_ascii=False)
    ret, msg, _ = await asyncio.to_thread(
        submit_and_dispatch_task,
        logger,
        reqid=reqid, first_ip=first_ip, real_ip=real_ip, email=email, uid=uid,
        domain=domain, module=ModuleType.VOCAL_ISOLATOR, task_cmd=task_cmd, task_req=task_req,
        credits_cost=credits_cost, task_sig=gpu_vocal, payload=payload,
    )
    if ret != RetCode.OK:
        return gen_res_dict(ret, msg, auth_info)

    res = {
        "ret": RetCode.OK,
        "msg": RetCode.OK.default_msg,
        "task_id": reqid,
        "islogin": login,
        "subscript": subscript,
        "credits_cost": credits_cost,
    }

    logger.info(
        f'vocal, reqid:{reqid}, domain:{domain}, islogin:{login}, subscript:{subscript}, credits_cost:{credits_cost}, '
        f'first_ip:{first_ip}, real_ip:{real_ip}, uid:{uid}, email:{email}, refer:{referer}, ret:{ret}'
    )
    return res

@app.post("/api/instrument")
async def instrument_endpoint(request: Request):
    ret = RetCode.OK
    msg = 'ok'
    task_cmd = '/api/instrument'

    real_ip = get_real_ip(request)
    first_ip = real_ip.split(',')[0].strip() if real_ip else DEFAULT_USER_FIRST_IP
    # 获取HTTP请求的Referer
    referer = request.headers.get("Referer", "Not provided")

    json_post_raw, err = await parse_json_body(request, logger)
    if err is not None:
        return err

    timestamp = json_post_raw.get('tstamp', 0)
    signature = get_str(json_post_raw, 'snature', '')

    tm = time.time()
    uid = parse_uid(json_post_raw.get("uid"))
    reqid = gen_reqid(uid, tm)
    localtime = time.localtime(tm)
    today = time.strftime(DAY_FORMAT, localtime)
    datetime = time.strftime("%Y%m%d_%H%M%S", localtime)

    email = get_str(json_post_raw, "email", '')
    domain = normalize_domain(get_str(json_post_raw, "domain", ''))
    upurl = get_str(json_post_raw, "upurl", '')

    if len(upurl.strip()) == 0:
        ret = RetCode.ERROR
        msg = f'upurl is invalid, reqid:{reqid}!'
        logger.warning(f'instrument, reqid:{reqid} domain:{domain} ip:{real_ip} uid:{uid} email:{email} msg:{msg} upurl:{upurl} referer:{referer}')
        return gen_res_dict(ret, msg)

    # 验证音频URL
    ret, msg, upfileinfo = validate_audio_url(upurl, reqid, first_ip, email, today, datetime, logger)
    if ret != RetCode.OK:
        logger.warning(f'instrument, reqid:{reqid} domain:{domain} real_ip:{real_ip} uid:{uid} email:{email} validate_audio_url failed: {msg}')
        return gen_res_dict(ret, msg)

    ret, msg = validate_signature(logger, timestamp, signature, upurl, datetime, reqid, first_ip, real_ip, uid, email, ModuleType.VOCAL_REMOVER)
    if ret != RetCode.OK:
        logger.warning(f'instrument, reqid:{reqid} domain:{domain} real_ip:{real_ip} uid:{uid} email:{email} validate_signature failed: {msg}')
        return gen_res_dict(ret, msg)

    required_credits = estimate_fixed_module_credits(domain, ModuleType.VOCAL_REMOVER) if is_credits_enabled(domain) else 0
    ret, msg, login, subscript, credits_cost = await asyncio.to_thread(
        validate_request,
        logger, real_ip, referer, reqid, email, today, uid, ModuleType.VOCAL_REMOVER, domain, request,
        required_credits=required_credits,
    )
    auth_info = {"islogin": login, "subscript": subscript}
    if ret != RetCode.OK:
        logger.info(
            f'instrument, reqid:{reqid} domain:{domain} first_ip:{first_ip} real_ip:{real_ip} uid:{uid} email:{email} '
            f'islogin:{login} subscript:{subscript} required_credits:{required_credits} ret:{ret}, msg:{msg}'
        )
        return gen_res_dict(ret, msg, auth_info)

    payload = build_payload(reqid, uid, email, domain, upfileinfo=upfileinfo)
    task_req = json.dumps(payload, ensure_ascii=False)
    ret, msg, _ = await asyncio.to_thread(
        submit_and_dispatch_task,
        logger,
        reqid=reqid, first_ip=first_ip, real_ip=real_ip, email=email, uid=uid,
        domain=domain, module=ModuleType.VOCAL_REMOVER, task_cmd=task_cmd, task_req=task_req,
        credits_cost=credits_cost, task_sig=gpu_instrument, payload=payload,
    )
    if ret != RetCode.OK:
        return gen_res_dict(ret, msg, auth_info)

    res = {
        "ret": RetCode.OK,
        "msg": RetCode.OK.default_msg,
        "task_id": reqid,
        "islogin": login,
        "subscript": subscript,
        "credits_cost": credits_cost,
    }

    logger.info(
        f'instrument, reqid:{reqid}, domain:{domain}, islogin:{login}, subscript:{subscript}, credits_cost:{credits_cost}, '
        f'first_ip:{first_ip}, real_ip:{real_ip}, uid:{uid}, email:{email}, refer:{referer}, ret:{ret}'
    )
    return res

@app.post("/api/video/intent")
async def video_intent_endpoint(request: Request):
    ret = RetCode.OK
    msg = 'ok'
    task_cmd = '/api/video/intent'

    real_ip = get_real_ip(request)
    first_ip = real_ip.split(',')[0].strip() if real_ip else DEFAULT_USER_FIRST_IP
    # 获取HTTP请求的Referer
    referer = request.headers.get("Referer", "Not provided")

    json_post_raw, err = await parse_json_body(request, logger)
    if err is not None:
        return err

    timestamp = json_post_raw.get('tstamp', 0)
    signature = get_str(json_post_raw, 'snature', '')

    tm = time.time()
    uid = parse_uid(json_post_raw.get("uid"))
    reqid = gen_reqid(uid, tm)
    localtime = time.localtime(tm)
    today = time.strftime(DAY_FORMAT, localtime)
    datetime = time.strftime("%Y%m%d_%H%M%S", localtime)

    email = get_str(json_post_raw, "email", '')
    domain = normalize_domain(get_str(json_post_raw, "domain", ''))
    content = get_str(json_post_raw, "content", '')
    uri = get_str(json_post_raw, "uri", "")

    ret, msg, video_params = validate_video_intent_params(
        logger, json_post_raw, content, uri, reqid, first_ip, real_ip, uid, email, referer,
    )
    if ret != RetCode.OK:
        logger.warning(f'video_intent, reqid:{reqid} domain:{domain} real_ip:{real_ip} uid:{uid} email:{email} content:{content} validate_video_intent_params failed: {msg}')
        return gen_res_dict(ret, msg)
    source = video_params["source"]
    sign_text = video_params["sign_text"]

    ret, msg = validate_signature(logger, timestamp, signature, sign_text, datetime, reqid, first_ip, real_ip, uid, email, ModuleType.VIDEO_INTENT)
    if ret != RetCode.OK:
        logger.warning(f'video_intent, reqid:{reqid} domain:{domain} real_ip:{real_ip} uid:{uid} email:{email} source:{source} content:{content} validate_signature failed: {msg}')
        return gen_res_dict(ret, msg)

    required_credits = estimate_video_intent_credits(domain) if is_credits_enabled(domain) else 0
    ret, msg, login, subscript, credits_cost = await asyncio.to_thread(
        validate_request,
        logger, real_ip, referer, reqid, email, today, uid, ModuleType.VIDEO_INTENT, domain, request,
        required_credits=required_credits,
    )
    auth_info = {"islogin": login, "subscript": subscript}
    if ret != RetCode.OK:
        logger.info(
            f'video_intent, reqid:{reqid} domain:{domain} first_ip:{first_ip} real_ip:{real_ip} uid:{uid} email:{email} '
            f'islogin:{login} subscript:{subscript} required_credits:{required_credits} content:{content} ret:{ret}, msg:{msg}'
        )
        return gen_res_dict(ret, msg, auth_info)

    payload = build_payload(
        reqid, uid, email, domain,
        content=content, uri=uri, source=source,
    )
    task_req = json.dumps(payload, ensure_ascii=False)
    ret, msg, _ = await asyncio.to_thread(
        submit_and_dispatch_task,
        logger,
        reqid=reqid, first_ip=first_ip, real_ip=real_ip, email=email, uid=uid,
        domain=domain, module=ModuleType.VIDEO_INTENT, task_cmd=task_cmd, task_req=task_req,
        credits_cost=credits_cost, task_sig=video_intent, payload=payload,
    )
    if ret != RetCode.OK:
        return gen_res_dict(ret, msg, auth_info)

    res = {
        "ret": RetCode.OK,
        "msg": RetCode.OK.default_msg,
        "task_id": reqid,
        "islogin": login,
        "subscript": subscript,
        "credits_cost": credits_cost,
    }

    logger.info(
        f'video_intent, reqid:{reqid}, domain:{domain}, islogin:{login}, subscript:{subscript}, credits_cost:{credits_cost}, '
        f'first_ip:{first_ip}, real_ip:{real_ip}, uid:{uid}, email:{email}, refer:{referer}, source:{source}, uri:{uri}, '
        f'content length:{len(content)}, content:{content}, ret:{ret}'
    )
    return res

@app.post("/api/video/create")
async def create_video(request: Request):
    ret = RetCode.OK
    msg = 'ok'
    task_cmd = '/api/video/create'

    real_ip = get_real_ip(request)
    first_ip = real_ip.split(',')[0].strip() if real_ip else DEFAULT_USER_FIRST_IP
    # 获取HTTP请求的Referer
    referer = request.headers.get("Referer", "Not provided")

    json_post_raw, err = await parse_json_body(request, logger)
    if err is not None:
        return err

    timestamp = json_post_raw.get('tstamp', 0)
    signature = get_str(json_post_raw, 'snature', '')

    tm = time.time()
    uid = parse_uid(json_post_raw.get("uid"))
    reqid = gen_reqid(uid, tm)
    localtime = time.localtime(tm)
    today = time.strftime(DAY_FORMAT, localtime)
    datetime = time.strftime("%Y%m%d_%H%M%S", localtime)

    email = get_str(json_post_raw, "email", '')
    domain = normalize_domain(get_str(json_post_raw, "domain", ''))
    content = get_str(json_post_raw, "content", '')
    if len(content) > 10000:
        logger.warning(
            f'reqid:{reqid} ip:{real_ip} uid:{uid} email:{email} '
            f'content truncated from {len(content)} to 10000 referer:{referer}'
        )
        content = content[:10000]

    message = get_str(json_post_raw, "message", '')
    ret, msg = validate_signature(logger, timestamp, signature, message, datetime, reqid, first_ip, real_ip, uid, email, ModuleType.VIDEO_CREATE)
    if ret != RetCode.OK:
        message_preview = message[:200] if isinstance(message, str) else message
        logger.warning(
            f'video_create, reqid:{reqid} domain:{domain} real_ip:{real_ip} uid:{uid} email:{email} '
            f'message:{message_preview!r} validate_signature failed: {msg}'
        )
        return gen_res_dict(ret, msg)

    intent_taskid = get_str(json_post_raw, "intent_taskid", "").strip()
    ret, msg, video_params = validate_video_create_params(
        logger, json_post_raw, content, reqid, first_ip, real_ip, uid, email, referer,
    )
    if ret != RetCode.OK:
        logger.warning(f'video_create, reqid:{reqid} domain:{domain} real_ip:{real_ip} uid:{uid} email:{email} validate_video_create_params failed: {msg}')
        return gen_res_dict(ret, msg)

    required_credits = estimate_video_credits(domain, video_params["duration"]) if is_credits_enabled(domain) else 0
    ret, msg, login, subscript, credits_cost = await asyncio.to_thread(
        validate_request,
        logger, real_ip, referer, reqid, email, today, uid, ModuleType.VIDEO_CREATE, domain, request,
        required_credits=required_credits,
    )
    auth_info = {"islogin": login, "subscript": subscript}
    if ret != RetCode.OK:
        logger.info(
            f'video_create, reqid:{reqid} domain:{domain} first_ip:{first_ip} real_ip:{real_ip} uid:{uid} email:{email} '
            f'islogin:{login} subscript:{subscript} required_credits:{required_credits} ret:{ret}, msg:{msg}'
        )
        return gen_res_dict(ret, msg, auth_info)

    payload = build_payload(
        reqid, uid, email, domain,
        content=content,
        **video_params,
    )
    task_req = json.dumps(payload, ensure_ascii=False)
    ret, msg, _ = await asyncio.to_thread(
        submit_and_dispatch_task,
        logger,
        reqid=reqid, first_ip=first_ip, real_ip=real_ip, email=email, uid=uid,
        domain=domain, module=ModuleType.VIDEO_CREATE, task_cmd=task_cmd, task_req=task_req,
        credits_cost=credits_cost, task_sig=video_create, payload=payload,
    )
    if ret != RetCode.OK:
        return gen_res_dict(ret, msg, auth_info)

    res = {
        "ret": RetCode.OK,
        "msg": RetCode.OK.default_msg,
        "task_id": reqid,
        "islogin": login,
        "subscript": subscript,
        "credits_cost": credits_cost,
    }

    logger.info(
        f'video_create, reqid:{reqid}, domain:{domain}, islogin:{login}, subscript:{subscript}, credits_cost:{credits_cost}, '
        f'first_ip:{first_ip}, real_ip:{real_ip}, uid:{uid}, email:{email}, '
        f'aspect:{video_params["aspect"]}, duration:{video_params["duration"]}, style:{video_params["style"]}, '
        f'modelcat:{video_params["modelcat"]}, modelname:{video_params["modelname"]}, intent_taskid:{intent_taskid}, '
        f'refer:{referer}, content length:{len(content)}, ret:{ret}'
    )
    return res

ALLOWED_TRANSCRIBE_FORMATS = ['json', 'txt', 'srt', 'vtt', 'ass']

@app.post("/api/transcribe")
async def transcribe_endpoint(request: Request):
    ret = RetCode.OK
    msg = 'ok'
    task_cmd = '/api/transcribe'

    real_ip = get_real_ip(request)
    first_ip = real_ip.split(',')[0].strip() if real_ip else DEFAULT_USER_FIRST_IP
    referer = request.headers.get("Referer", "Not provided")

    json_post_raw, err = await parse_json_body(request, logger)
    if err is not None:
        return err
    timestamp = json_post_raw.get('tstamp', 0)
    signature = get_str(json_post_raw, 'snature', '')

    tm = time.time()
    uid = parse_uid(json_post_raw.get("uid"))
    reqid = gen_reqid(uid, tm)
    today = time.strftime(DAY_FORMAT, time.localtime(tm))
    datetime = time.strftime("%Y%m%d_%H%M%S", time.localtime(tm))

    email = get_str(json_post_raw, "email", '').strip()
    domain = normalize_domain(get_str(json_post_raw, "domain", ''))

    upurl = get_str(json_post_raw, "upurl", '')
    language = get_str(json_post_raw, "language", 'en') or 'en'
    output_format = (get_str(json_post_raw, "format", 'json') or 'json').strip().lower()

    if output_format not in ALLOWED_TRANSCRIBE_FORMATS:
        logger.warning(f'transcribe, reqid:{reqid} domain:{domain} real_ip:{real_ip} uid:{uid} email:{email} Invalid format: {output_format}')
        return gen_res_dict(RetCode.ERROR, f'Invalid format: {output_format}')

    engine = resolve_transcribe_engine(language)
    if engine != 'whisper':
        logger.warning(
            f'transcribe, reqid:{reqid} domain:{domain} real_ip:{real_ip} uid:{uid} email:{email} '
            f'language:{language} unsupported transcribe engine: {engine}'
        )
        return gen_res_dict(RetCode.ERROR, f'unsupported transcribe engine: {engine}')

    is_internal_transcribe = email == VIDEO_TTS_TRANSCRIBE
    if is_internal_transcribe and not is_trusted_internal_request(request, real_ip, logger=logger):
        logger.warning(
            f'transcribe, reqid:{reqid} domain:{domain} real_ip:{real_ip} uid:{uid} email:{email} '
            f'untrusted internal transcribe caller rejected'
        )
        return gen_res_dict(RetCode.LOGIN_EXPIRED, RetCode.LOGIN_EXPIRED.default_msg)

    if is_internal_transcribe:
        ret, msg, upfileinfo = validate_internal_tts_url(upurl, reqid, first_ip, email, today, datetime, logger)
        validate_fn_name = 'validate_internal_tts_url'
    else:
        ret, msg, upfileinfo = validate_audio_url(upurl, reqid, first_ip, email, today, datetime, logger)
        validate_fn_name = 'validate_audio_url'
    if ret != RetCode.OK:
        logger.warning(f'transcribe, reqid:{reqid} domain:{domain} real_ip:{real_ip} uid:{uid} email:{email} {validate_fn_name} failed: {msg}')
        return gen_res_dict(ret, msg)

    ret, msg = validate_signature(logger, timestamp, signature, upurl, datetime, reqid, first_ip, real_ip, uid, email, ModuleType.TRANSCRIBE)
    if ret != RetCode.OK:
        logger.warning(f'transcribe, reqid:{reqid} domain:{domain} first_ip:{first_ip} real_ip:{real_ip} uid:{uid} email:{email} validate_signature failed: {msg}')
        return gen_res_dict(ret, msg)

    required_credits = (
        0 if is_internal_transcribe
        else (estimate_fixed_module_credits(domain, ModuleType.TRANSCRIBE) if is_credits_enabled(domain) else 0)
    )
    ret, msg, login, subscript, credits_cost = await asyncio.to_thread(
        validate_request,
        logger, real_ip, referer, reqid, email, today, uid, ModuleType.TRANSCRIBE, domain, request,
        required_credits=required_credits,
    )
    auth_info = {"islogin": login, "subscript": subscript}
    if ret != RetCode.OK:
        logger.info(
            f'transcribe, reqid:{reqid} domain:{domain} first_ip:{first_ip} real_ip:{real_ip} uid:{uid} email:{email} '
            f'islogin:{login} subscript:{subscript} required_credits:{required_credits} ret:{ret}, msg:{msg}'
        )
        return gen_res_dict(ret, msg, auth_info)

    payload = build_payload(
        reqid, uid, email, domain,
        upfileinfo=upfileinfo, language=language, output_format=output_format,
    )
    task_req = json.dumps(payload, ensure_ascii=False)
    ret, msg, _ = await asyncio.to_thread(
        submit_and_dispatch_task,
        logger,
        reqid=reqid, first_ip=first_ip, real_ip=real_ip, email=email, uid=uid,
        domain=domain, module=ModuleType.TRANSCRIBE, task_cmd=task_cmd, task_req=task_req,
        credits_cost=credits_cost, task_sig=transcribe_whisper, payload=payload,
    )
    if ret != RetCode.OK:
        return gen_res_dict(ret, msg, auth_info)

    endtm = time.time()
    cost = int(endtm - tm)

    res = {
        "ret": RetCode.OK,
        "msg": RetCode.OK.default_msg,
        "task_id": reqid,
        "islogin": login,
        "subscript": subscript,
        "credits_cost": credits_cost,
    }

    logger.info(
        f'transcribe, reqid:{reqid}, domain:{domain}, islogin:{login}, subscript:{subscript}, credits_cost:{credits_cost}, '
        f'first_ip:{first_ip}, real_ip:{real_ip}, uid:{uid}, email:{email}, '
        f'engine:{engine}, language:{language}, format:{output_format}, upurl:{upurl}, '
        f'cost:{cost}, refer:{referer}, ret:{ret}'
    )
    return res

#if __name__ == "__main__":
#    import uvicorn

#    parser = argparse.ArgumentParser(description='Simple TCP server.')
#    parser.add_argument('--port', type=int, required=True, help='Port number to listen on')
#    args = parser.parse_args()
    
#    log_config = uvicorn.config.LOGGING_CONFIG
#    log_config["formatters"]["access"]["fmt"] = "%(asctime)s-%(filename)s[line:%(lineno)d]-%(levelname)s: %(message)s"
#    log_config["formatters"]["default"]["fmt"] = "%(asctime)s-%(filename)s[line:%(lineno)d]-%(levelname)s: %(message)s"

#    uvicorn.run(app, host="0.0.0.0", port=args.port, reload=False, log_config=log_config)