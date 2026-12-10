# 多站点（Domain）积分消费全链路改造方案（生成侧与 UserServer 协同版）

- 日期：2026-12-10
- 状态：待评审
- 关联文档：`caluma-userserver`《订阅用户生成任务积分扣减与退还设计方案》
- 涉及范围：`common/cmwk_common`、`uscm`、各业务 Worker（`tts` / `sound` / `video` / `cover`）、与 `caluma-userserver (/inapi/*)` 的跨服务契约

---

## 1. 背景与双端职责边界

### 1.1 背景
当前 `cm-worker` 仓库中的积分预估模块 `uscm/build_assets/config/credits_config.py` 将各模块积分单价写为全局常量，未与站点 `domain`（`caluma.ai`、`mogofun.com`、`aivoicelab.net`）绑定。与此同时，下游 `caluma-userserver` 已明确采用**「预扣（`deducted`）+ 完成核销（`settled` / 差额退还 `task_settle_diff`）+ 失败/超时退还（`refunded` / 跨周期跳过 `refund_skipped`）」**的账本状态机，并通过 `_CREDIT_DOMAIN_HANDLERS` 按 `domain` 隔离异构用户表。

若上游生成侧（`cm-worker`）不按 `domain` 对齐积分定价策略并补齐预检分流、幂等重试、投递异常回滚与超时边界，双端联调时将出现新站点拒单（`ret=1`）、部分余额与 0 余额行为倒挂、Broker 抖动漏退分以及长任务超时竞态等问题。

### 1.2 双端职责划分（`cm-worker` vs `caluma-userserver`）

| 职责域 | `cm-worker`（`uscm` + `cmwk_common` + Workers） | `caluma-userserver`（账本与用户中心） |
|---|---|---|
| **定价与计费公式** | **唯一负责人**：在 `cmwk_common.credits_policy` 按 `(domain, module, params)` 计算预估积分 `credits_cost` 及实际消耗 `actual_credits_cost`。 | 不感知文本字数、视频档位等业务计费公式，仅校验 `credits_cost >= 0` 的合法性与账户余额。 |
| **多站点（Domain）路由** | `DOMAIN_CREDITS_POLICIES`：对已开通积分站点（`caluma.ai`）计算 `credits_cost > 0`；未开通站点（`mogofun.com`、`aivoicelab.net`）显式置 `enabled=False` 产出 `0`。 | `_CREDIT_DOMAIN_HANDLERS`：`credits_cost == 0` 全站点放行；`credits_cost > 0` 仅允许已注册站点扣费，未注册站点返回 `RetCode.ERROR (1)`。 |
| **准入分流与并发扣费** | 调 `/inapi/userinfo` 区分「免费配额用户（`credits_cost=0`）」与「订阅积分用户（`credits_cost>0`）」，并做轻量余额预检快速拦截。 | 在 `/inapi/generateadd` 内通过 `SELECT ... FOR UPDATE` 行锁做**最终强一致余额与有效期校验**，原子更新 `used_credits`、任务记录与 `caluma_credit_ledger` 流水。 |
| **幂等与防重扣** | 生成全局唯一 `reqid` 作为 `task_id`；`generateadd` 网络超时可用同一 `task_id` 安全重试 1 次。 | `uk_generate_taskid_domain` + `uk_ledger_biz` 唯一索引兜底，相同 `(task_id, domain)` 幂等返回原记录，不重复扣费。 |
| **异常补偿与退费** | 1) Celery `dispatch` 失败当场调 `/inapi/updatetask(failed)` 实时回滚；<br>2) Worker 执行异常调 `/inapi/updatetask(failed)`；<br>3) Worker 任务硬超时小于 UserServer 僵尸回收窗口。 | 1) `updatetask(failed)` 行锁校验 `credits_status == 'deducted'` 及 `credits_cycle_firstday` 执行同周期退分或跨周期 `refund_skipped`；<br>2) 定时巡检 `> 60 min` 的 `deducted` 僵尸任务自动退分。 |

---

## 2. 生成侧（`cm-worker`）Review 与结合服务端方案的修正清单

结合 `cm-worker` 现网代码与 `caluma-userserver` 设计文档，逐项梳理出 **8 项必须对齐与修复的问题**：

| # | 审查维度 | `cm-worker` 现状 / 初版隐患 | 对齐 `caluma-userserver` 后的改造方案 |
|---|---|---|---|
| 1 | **策略归属与差额结算字段名对齐** | 1) `credits_config.py` 在 `uscm` 私有目录下，Worker 无法复用计费公式算实际消耗；<br>2) 初版拟定差额字段名为 `actual_credits`，与服务端契约不一致。 | 1) 下沉至公共包 `common/cmwk_common/credits_policy.py`；<br>2) `userserver_worker.py` 新增可选参数并**严格对齐服务端字段名 `actual_credits_cost`**。 |
| 2 | **部分余额不足与 0 余额的免费配额倒挂** | `request_util.py` 先调 `validate_request` 后算积分：用户剩 `10` 分时 `subscript == ACTIVE(1)` 直接放行，随后 `generateadd` 扣 `99` 分报 `ret=21` 失败；但当用户花光剩 `0` 分（`LIMIT_EXCEEDED=101`）时，`request_util.py:149` 反而回退走每日免费次数配额并以 `credits_cost=0` 放行，导致**「剩 10 分报错用不了、剩 0 分反而能免费生成」**。 | **预估前置 + 消除订阅期混扣**：<br>1) 先算 `required_credits` 再进 `validate_request`；<br>2) 解析 `/inapi/userinfo` 的 `total_credits - used_credits`（兼容 `remaining_credits`），订阅有效期内（`ACTIVE` 或 `LIMIT_EXCEEDED`）统一走积分池，不再回退免费次数；余额 `< required_credits` 直接返回 `RetCode.SUBSCRIPTION_LIMIT_EXCEEDED (21)`。 |
| 3 | **`post_generate_add` 吞错误码消息与超时悬空** | 1) `userserver_producer.py:122` 在 `ret != 0` 时将 `msg` 硬编码覆盖为 `"generateadd failed"`，丢失了服务端精确返回的 `"subscription expired"` / `"subscription limit exceeded"`；<br>2) 若服务端扣费提交成功但 HTTP 响应网络读超时，`uscm` 直接报错退出，积分被白锁 60 分钟等巡检。 | 1) 原样透传服务端返回的 `ret`、`msg` 及余额字段（`remaining_credits` 等）；<br>2) 利用服务端 `(task_id, domain)` 唯一键幂等特性，在 `post_generate_add` 遇到瞬时传输/读超时异常时用同一 `reqid` 安全重试 1 次。 |
| 4 | **Celery `dispatch` 失败积分泄漏** | `post_generate_add` 预扣成功后（`credits_status='deducted'`），若 `dispatch(task_sig, payload)` 抛异常，`uscm_server.py` 直接返回 `RetCode.ERROR`，不通知服务端失败，用户需等 60 分钟僵尸巡检才能拿回积分。 | 统一封装 `submit_and_dispatch_task`：`dispatch` 捕获异常后立即同步调用 `update_task_status(reqid, domain, TaskStatus.FAILED, ...)` 实时触发服务端 `task_refund`，60 分钟巡检仅作进程崩溃级终极兜底。 |
| 5 | **双端 Domain 注册表联动安全** | 服务端 `_CREDIT_DOMAIN_HANDLERS` 对未接入积分制的站点（`mogofun.com`、`aivoicelab.net`）一旦收到 `credits_cost > 0` 会直接报 `RetCode.ERROR (1)` 拒单；若上游不绑定 `domain`，其他站点登录态演进后会立刻触发拒单故障。 | `DOMAIN_CREDITS_POLICIES` 显式按站点声明 `enabled`：当前仅 `caluma.ai` 为 `enabled=True`，其余站点显式 `enabled=False`（恒返回 `0`）。新站点开积分必须遵循**「先上线服务端 Handler，再开启上游 Policy」**顺序。 |
| 6 | **计费入参漏项与全模块覆盖** | 1) `/api/gensound` 有 `num`（生成条数）参数，原函数固定返 `3` 未乘 `num`；<br>2) `/api/genaudio` 未预留 `modelcat` 差异倍率；<br>3) 其余 5 个音频工具模块及内部转写回调 `email == VIDEO_TTS_TRANSCRIBE` 未纳入统一计费契约。 | 1) `SOUND` 计入 `num` 并校验 `num` 上下限；<br>2) `TTS` 支持 `modelcat` 可选倍率；<br>3) 9 个 `ModuleType` 全覆盖；`VIDEO_TTS_TRANSCRIBE` 内部子调用显式免计费（`credits_cost=0`）。 |
| 7 | **长耗时任务与服务端 60 分钟僵尸回收的 SLA 竞态** | 服务端每 10 分钟扫描 `credits_status='deducted' AND created_at < NOW() - 60min` 自动置 `failed` 并退分。若 `htmlvideo-worker` 排队+渲染超过 60 分钟后才上报 `complete`，服务端虽保持 `refunded` 不重扣，但用户会同时拿到退回的积分与视频产物。 | 收敛各 Worker Celery 任务超时上限（音频类 `time_limit <= 15min`，视频类 `time_limit <= 50min`，严格小于服务端 `60min` 回收阈值），并在联调项中建议服务端对已 `refunded` 任务拒绝迟到 `complete` 覆写 `out_path`。 |
| 8 | **现存运行时 Bug 与 `domain` 清洗** | 1) `uscm_server.py:41` 漏导入 `estimate_video_sound_credits` 导致 `/api/gensound` 触发 `NameError`；<br>2) `uscm_server.py` 将未 `strip/lower` 的原始 `domain` 传给 `post_generate_add` 和 `build_payload`。 | 1) 移除旧 `credits_config.py`，统一从 `cmwk_common.credits_policy` 导入；<br>2) 请求入口第一时间执行 `domain = normalize_domain(raw_domain)` 并贯穿全链路。 |

---

## 3. 端到端交互时序与状态契约

### 3.1 跨服务完整时序（`uscm` + `cmwk_common` + `caluma-userserver` + `Worker`）

```mermaid
sequenceDiagram
    autonumber
    participant FE as 前端 (Web)
    participant U as USCM Server
    participant P as cmwk_common.credits_policy
    participant US as caluma-userserver (/inapi/*)
    participant B as Redis / Celery Broker
    participant W as GPU / Video Worker

    FE->>U: POST /api/<module> (domain, email, params + Cookie)
    U->>U: domain = normalize_domain(domain) & 参数/签名校验
    U->>P: estimate_*_credits(domain, **params)
    P-->>U: required_credits (未启用积分的 domain 返回 0)

    U->>US: POST /inapi/userinfo (email, domain)
    US-->>U: user_subscript, total_credits, used_credits

    alt 订阅有效期内但预检余额不足 (total - used < required_credits)
        U-->>FE: ret=21 (SUBSCRIPTION_LIMIT_EXCEEDED) [快速拦截，免写库加锁]
    else 预检通过 (有效订阅 -> credits_cost=required_credits; 未订阅免费层 -> credits_cost=0)
        U->>US: POST /inapi/generateadd (task_id=reqid, domain, email, credits_cost)
        Note over U,US: 若网络读超时，凭借服务端 uk_generate_taskid_domain 唯一索引，同 task_id 安全重试 1 次
        alt 服务端 FOR UPDATE 行锁校验失败 (并发耗尽 / 刚过期 / 用户异常)
            US-->>U: ret=21 / 20 / 12 / 2, msg, remaining_credits
            U-->>FE: 原样透传 ret 与 msg
        else 原子预扣并创建任务成功 (credits_status = 'deducted' 或 'none')
            US-->>U: ret=0, record_id, credits_status, remaining_credits
            U->>B: dispatch(task_sig, payload)
            alt Celery Broker 投递异常
                B--xU: Exception
                U->>US: POST /inapi/updatetask (task_id, domain, task_status='failed', task_message='dispatch failed...')
                Note over US: deducted -> refunded (同事务回退 used_credits 并写 task_refund 流水)
                U-->>FE: ret=1, msg="dispatch failed"
            else 投递成功
                U-->>FE: ret=0, task_id, islogin, subscript, credits_cost, remaining_credits
                B->>W: 消费 payload (执行时长受 Celery time_limit < 60min 约束)
                opt 多阶段中间状态 (如 video_inited ~ video_rendered)
                    W->>US: POST /inapi/updatetask (task_status='video_ttsed'...)
                    Note over US: 仅更新进度，不动 credits_status
                end
                alt 任务执行成功
                    W->>US: POST /inapi/updatetask (task_status='complete', out_path, actual_credits_cost?)
                    Note over US: deducted -> settled (若 actual_credits_cost < credits_cost 则退差额写 task_settle_diff)
                else 任务执行失败 / Worker 捕获超时
                    W->>US: POST /inapi/updatetask (task_status='failed', task_message)
                    Note over US: 同周期 -> refunded; 跨过期重订周期 -> refund_skipped
                end
            end
        end
    end
```

### 3.2 用户身份、订阅状态与积分消费映射表（消除逻辑倒挂）

在启用积分制的站点（如 `caluma.ai`），`validate_request` 按下表严格映射准入结果与最终传给 `/inapi/generateadd` 的 `credits_cost`：

| 登录态 (`login`) | `/inapi/userinfo` 返回 `user_subscript` | 预检条件 | 走免费配额 (`use_strategy`)？ | 传给 `generateadd` 的 `credits_cost` | 超限 / 失败返回码 `RetCode` |
|---|---|---|---|---|---|
| `0`（游客） | 恒为 `UNSUBSCRIBED (0)` | 当日/当月游客次数校验 | **是（`guest` 规则）** | `0` | `LOGIN_REQUIRED (10)` |
| `1`（已登录） | `UNSUBSCRIBED (0)`（从未订阅） | 当日/当月登录免费次数校验 | **是（`logged_in` 规则）** | `0` | `FREE_LIMIT_EXCEEDED (12)` |
| `1`（已登录） | `EXPIRED (100)`（订阅已过期） | 允许退回登录免费次数体验；免费次数耗尽后提示续订 | **是（`logged_in` 规则）** | `0`（避免传 `>0` 被 `generateadd` 拒单） | 免费次数内 `OK (0)`；超限报 `SUBSCRIPTION_EXPIRED (20)` |
| `1`（已登录） | `LIMIT_EXCEEDED (101)`（有效期内 `used >= total`） | `required_credits > 0` 时直接判定额度不足 | **否（禁止回退免费次数，消除倒挂）** | 不进入 `generateadd` | `SUBSCRIPTION_LIMIT_EXCEEDED (21)` |
| `1`（已登录） | `ACTIVE (1)`（有效期内 `used < total`） | 比较 `remaining = total - used` 与 `required_credits` | **否（纯走订阅积分池）** | 充足时传 `required_credits`；不足时不进入 `generateadd` | 充足时 `OK (0)`（并发不足由 `generateadd` 兜底返 `21`）；预检不足直接返 `SUBSCRIPTION_LIMIT_EXCEEDED (21)` |

> **关键说明**：上表确保了在有效订阅期内，无论用户剩余 `0` 积分（`LIMIT_EXCEEDED`）还是剩余 `10` 积分不够支付 `99` 积分的视频任务（`ACTIVE` 但余额不足），行为 100% 一致——均返回 `RetCode.SUBSCRIPTION_LIMIT_EXCEEDED (21)` 触发前端升级/加购弹窗，彻底消除倒挂。

---

## 4. `cm-worker` 各模块详细改造设计

### 4.1 公共多站点积分策略：`common/cmwk_common/credits_policy.py`

新建 `common/cmwk_common/credits_policy.py`（通过 `common/sync_cmwk_common.sh` 同步至 `uscm` 与各 `worker`），删除原 `uscm/build_assets/config/credits_config.py`。

```python
# -*- coding: utf-8 -*-
"""多站点（Domain）积分定价策略与计算逻辑。

注意：新增启用积分的 domain（enabled=True）前，必须确认下游 caluma-userserver
已在 _CREDIT_DOMAIN_HANDLERS 中注册该 domain，否则 /inapi/generateadd 会返回 ret=1 拒单。
"""

from dataclasses import dataclass, field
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
        import math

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
            # 补齐 240s (4min -> 249) 中间结算档，消除 180s~300s 跨度过大导致选 5min 出 3.5min 不退差价的盲区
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
```

---

### 4.2 Producer 客户端升级：`common/cmwk_common/userserver_producer.py`

对齐 `caluma-userserver` 第 5.1 节 `/inapi/generateadd` 与 `/inapi/userinfo` 契约：

1. **兼容解析剩余积分辅助函数 `extract_remaining_credits`**：
   服务端 `/inapi/userinfo` 返回 `total_credits` 与 `used_credits`（而 `/inapi/generateadd` 额外返回 `remaining_credits`），统一提取逻辑：
   ```python
   def extract_remaining_credits(info: dict | None) -> int | None:
       """从 userinfo 或 generateadd 响应中提取剩余可用积分；字段缺失时返回 None（交由下游事务兜底）。"""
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
   ```

2. **`post_generate_add` 幂等重试、错误码透传与响应元数据保留**：
   - **安全重试 1 次**：由于 `caluma-userserver` 建有 `uk_generate_taskid_domain (task_id, domain)` 并在命中重复键时幂等返回原记录不双扣，当 `httpx.post` 抛出 `httpx.TimeoutException` 或 `httpx.TransportError` 时，使用同一 `payload`（相同 `task_id=reqid`）立即重试 1 次，大幅降低网络毛刺导致的预扣悬空概率。
   - **原样透传错误码与 `msg`**：当 `ret != 0`（如 `21` 积分不足、`20` 订阅过期、`12` 未订阅、`2` 用户不存在）时，解析 `msg = str(parsed.get("msg") or "generateadd failed")`，不再用硬编码字符串覆盖。
   - **可选返回扩展信息**：保留 `parsed` 中的 `remaining_credits` / `credits_status` / `record_id`（可新增 `post_generate_add_ex(...) -> tuple[int, str, dict]` 或保持向后兼容）。

---

### 4.3 Worker 客户端升级：`common/cmwk_common/userserver_worker.py`

精确对齐 `caluma-userserver` 第 5.2 节 `/inapi/updatetask` 的差额结算参数名 **`actual_credits_cost`**：

```python
def post_update_task(
    logger,
    task_id: str,
    domain: str,
    *,
    task_status: str | None = None,
    task_message: str | None = None,
    out_path: str | None = None,
    task_cmd: str | None = None,
    task_req: str | None = None,
    reqid: str | None = None,
    generate_content: str | None = None,
    actual_credits_cost: int | None = None,
) -> tuple[int, str]:
    ...
    if actual_credits_cost is not None:
        payload["actual_credits_cost"] = int(actual_credits_cost)
```

并在 `update_task_status` 中同步透传 `actual_credits_cost: int | None = None`（仅当 `task_status == TaskStatus.COMPLETE` 且某业务模块需要按实际产物退差价时传入；不传时服务端默认按预扣全额核销为 `settled`）。

---

### 4.4 `uscm` 准入校验与提交回滚封装

#### 1. `uscm/build_assets/utility/request_util.py` — `validate_request` 改造
传入前置算好的 `required_credits: int = 0`，返回 `(ret, msg, login, subscript, credits_cost)`：

```python
if domain == "caluma.ai":
    # 内部转写子调用特殊放行（父任务 video_create 已统一扣费，此处不再重复鉴权或扣积分）
    if module == ModuleType.TRANSCRIBE and email == "video_tts_transcribe":
        return RetCode.OK, RetCode.OK.default_msg, 0, SubscriptionStatus.UNSUBSCRIBED, 0

    email = email.strip() if isinstance(email, str) else str(email or "").strip()
    if email:
        session, reason = authenticate_request(request, domain, logger=logger)
        if session is None or session.email != email:
            return RetCode.LOGIN_EXPIRED, RetCode.LOGIN_EXPIRED.default_msg, 0, SubscriptionStatus.UNSUBSCRIBED, 0

        login = 1
        ret_ui, msg_ui, user_info = fetch_userinfo(logger, reqid, email, domain)
        subscript = SubscriptionStatus.UNSUBSCRIBED
        remaining_credits = None
        if ret_ui == 0 and isinstance(user_info, dict):
            try:
                subscript = int(user_info.get("user_subscript", SubscriptionStatus.UNSUBSCRIBED))
            except (TypeError, ValueError):
                subscript = SubscriptionStatus.UNSUBSCRIBED
            remaining_credits = extract_remaining_credits(user_info)

        # 分支 A：有效期内已耗尽（101） -> 直接拦截报 21，禁止回退免费次数造成倒挂
        if subscript == SubscriptionStatus.LIMIT_EXCEEDED and required_credits > 0:
            return (
                RetCode.SUBSCRIPTION_LIMIT_EXCEEDED,
                RetCode.SUBSCRIPTION_LIMIT_EXCEEDED.default_msg,
                login,
                subscript,
                0,
            )

        # 分支 B：订阅有效（1） -> 预检剩余积分是否够本次任务消耗
        if subscript == SubscriptionStatus.ACTIVE:
            if required_credits > 0 and remaining_credits is not None and remaining_credits < required_credits:
                return (
                    RetCode.SUBSCRIPTION_LIMIT_EXCEEDED,
                    RetCode.SUBSCRIPTION_LIMIT_EXCEEDED.default_msg,
                    login,
                    subscript,
                    0,
                )
            return RetCode.OK, RetCode.OK.default_msg, login, subscript, required_credits

        # 分支 C：从未订阅（0）或已过期（100） -> 走登录免费次数配额，credits_cost 恒为 0
        day_count, month_count = fetch_generate_counts(logger, reqid, first_ip, email, userid, domain, module)
        ret, msg = can_use_service(domain, module, True, day_count, month_count)
        if ret == RetCode.OK:
            return RetCode.OK, msg, login, subscript, 0

        if subscript == SubscriptionStatus.EXPIRED:
            return RetCode.SUBSCRIPTION_EXPIRED, RetCode.SUBSCRIPTION_EXPIRED.default_msg, login, subscript, 0
        return ret, msg, login, subscript, 0

    # 未登录游客 -> 走 guest 免费次数配额，credits_cost 恒为 0
    day_count, month_count = fetch_generate_counts(logger, reqid, first_ip, "", userid, domain, module)
    ret, msg = can_use_service(domain, module, False, day_count, month_count)
    return ret, msg, 0, SubscriptionStatus.UNSUBSCRIBED, 0
```

#### 2. `uscm/build_assets/uscm_server.py` — 统一提交派发与 `dispatch` 失败即时退分
所有 9 个生成端点统一遵循以下标准流程：
1. `domain = normalize_domain(json_post_raw.get("domain", ""))`
2. 业务参数校验 & HMAC 签名校验（补充 `/api/gensound` 对 `num` 的范围限制 `1 <= num <= MAX_SOUND_NUM`）。
3. 调用 `cmwk_common.credits_policy` 对应函数计算 `required_credits`（若 `domain` 不在 `ALLOWED_DOMAINS`，`validate_request` 会拦截；也可先校验 `domain in ALLOWED_DOMAINS` 再算 `required_credits`）。
4. 调用 `ret, msg, login, subscript, credits_cost = validate_request(..., required_credits=required_credits)`。
5. 调用 `submit_and_dispatch_task(...)`：
   - 先调 `post_generate_add(..., credits_cost=credits_cost)`；若返回非 `0`（如并发下服务端行锁返回 `21` 或 `20`），直接 `return gen_res_dict(ret, msg, auth_info)`；
   - 再调 `dispatch(task_sig, payload)`；**一旦抛异常，当场调用 `update_task_status(logger, reqid, domain, TaskStatus.FAILED, payload_msg=f"dispatch failed: {e}")`**，触发服务端将刚写入的 `deducted` 记录原子退分为 `refunded`。
6. 返回响应附上 `"credits_cost": credits_cost`，日志统一打印 `domain` 与 `credits_cost`。

---

### 4.5 Worker 超时边界与服务端 60 分钟僵尸回收对齐

`caluma-userserver` 定时巡检规则为：扫描 `credits_status = 'deducted' AND created_at < NOW() - INTERVAL 60 MINUTE` 自动置为 `failed` 并退还积分。

为防止「60 分钟服务端已自动退分，65 分钟 Worker 跑完上报 `complete` 导致用户既退了积分又白拿成品」的窗口竞态，双端约定以下 SLA：

| 任务队列 / Worker | 涵盖模块 | Worker 任务硬超时上限 (`time_limit`) | 服务端僵尸回收阈值 | 说明 |
|---|---|---|---|---|
| `gsvtts` / `indextts` / `stable-sound` | `tts`, `sound` | `<= 10 min` | `60 min` | 单次合成通常在数秒至数十秒内完成，异常时快速失败退分。 |
| `audio` / `cover` / `transcribe` | `audio_extractor`, `vocal_*`, `cover`, `transcribe` | `<= 20 min` | `60 min` | 大音频下载+分离+合成控制在 20 分钟内。 |
| `htmlvideo-worker` (`video_intent`) | `video_intent` | `<= 5 min` | `60 min` | 意图识别轻量调用。 |
| `htmlvideo-worker` (`video_create`) | `video_create` | `<= 50 min`（捕获 `SoftTimeLimitExceeded` 主动上报 `FAILED`） | `60 min`（若峰值排队较长，建议服务端对 `video_create` 放宽至 `90 min`） | Worker 在硬超时前主动发 `updatetask(failed)` 干净退分，不留僵尸。 |

> **给 `caluma-userserver` 侧的一条补充联调建议**：在 `/inapi/updatetask` 收到迟到的 `task_status == 'complete'` 但数据库发现 `record.credits_status == 'refunded'`（已被超时巡检退过费）时，除保持 `credits_status = 'refunded'` 并打 `WARNING` 日志外，建议考虑**不覆盖 `task_status='complete'` 与 `out_path`**（或单独记录指标告警），避免超时参数设置过紧时被批量套利。

---

### 4.6 视频生成（`htmlvideo-worker`）按实际时长退差价设计

#### 1. 业务成因与现有流水线衔接
在 `htmlvideo-worker` 的 `step_storyboard`（`html_utility/storyboard.py`）中，虽然内置了 `75%` 口播字数短缺扩写重试机制（`_check_duration_shortfall`），但在以下两类合法业务场景中，成品视频时长仍会显著短于用户所选档位：
- **逐字稿模式（`VO_MODE = verbatim`）**：用户粘贴了固定短文案（如仅够播 55s）却在前端选择了 `180s` 或 `300s` 档位，流水线按规则豁免扩写以忠实还原原文；
- **扩写重试上限**：简短主题经 1 次扩写重试后实际分镜与 TTS 配音总长仍仅落入更低时长档位。

因此，采用**「提交时按所选档位预扣上限，渲染完成后按最终 MP4 实际时长多退少不补（`task_settle_diff`）」**最为合理。

#### 2. 初版退差价建议 Review 与 5 项关键修正

| # | 初版建议点 | 代码走查后的修正与补充 |
|---|---|---|
| 1 | 直接按前端 4 个价格档位（`60/120/180/300`）做阶梯退差 | **补齐 `240s -> 249` 中间结算档**：`caluma.ai` 定价规律在 `>= 60s` 区间本质为「首分钟 `99` 分 + 此后每分钟 `+50` 分」，前端仅隐藏了 4 分钟选项。若结算直接从 `180s(199)` 跳到 `300s(299)`，用户选 `300s` 实际出 `205s`（少 1 分 35 秒）将 1 分不退。在 `settle_tiers` 中显式配置 `((60, 99), (120, 149), (180, 199), (240, 249), (300, 299))` + `tier_grace_s = 5.0s`，既保证账单全是整档数字，又消除了 3~5 分钟的大跨度盲区；同时放弃「按秒线性退差」，避免 90% 正常达标视频（如选 120s 出 117s）产生 1~2 分的碎额 `task_settle_diff` 流水噪音。 |
| 2 | 每次完成都在 `SyncJob` 上携带 `actual_credits_cost` | **仅在真正触发降档（`tier_credits < estimated`）时才传 `actual_credits_cost`，无差额时返回 `None`**：绝大多数正常达标任务无需退差价，不传该字段可让 `caluma-userserver` 在 `/inapi/updatetask(complete)` 时只做 `generate_records` 单表状态更新（`deducted -> settled`），免去对 `caluma_users` 表的 `SELECT ... FOR UPDATE` 行锁竞争。 |
| 3 | 使用 `ffprobe` 探测 MP4 时长 | **环境已核实 + 增加文件存在性与非有限浮点数校验**：`htmlframes-image:0.1` 基础镜像及 HyperFrames 已内置 `ffprobe`（`test_step_render.py` 已在使用）。补充：① 在探测前先校验 `os.path.isfile(output_path) and os.path.getsize(output_path) > 0`（修补 `htmlvideo_task.py:348` 仅判断字符串非空的疏漏）；② 过滤 `"N/A"`、`NaN`、`Inf` 及 `<= 0` 返回值，任何探测异常只记 `WARNING` 并降级为 `None`（按预扣全额核销），绝不阻塞成品交付。 |
| 4 | `file_delivery.py` 的 QUIC 降级 `rsync` 链路兼容性 | **已核实兼容**：`deliver_job` 在 QUIC 失败降级 `rsync` 时使用 `dataclasses.replace(job, proxies=..., transport="rsync")`，在 `SyncJob` 新增带默认值的 `actual_credits_cost: Optional[int] = None` 后，降级副本与 `complete_sync_job` 均天然保留该字段，且不影响现有单元测试。 |
| 5 | `caluma-userserver` 侧 `task_settle_diff` 的跨周期与锁顺序约束 | **新增双端契约提醒**：服务端在处理 `complete` 且 `actual_credits_cost < record.credits_cost` 退差额时，必须复用与 `failed` 退费相同的两项保护：① **严格遵守加锁顺序**（先锁 `caluma_users FOR UPDATE` 再锁 `generate_records`），防止与 `generateadd` / Stripe Webhook 产生环形死锁；② **校验 `user.usable_firstday == record.credits_cycle_firstday`**，若任务执行期间用户恰好跨过期重订清零过积分，则跳过扣减新周期 `used_credits`（仅置为 `settled` 并记录备注），防止旧周期差额污染新周期额度。 |

#### 3. `caluma.ai` 视频退差价对照示例（`tier_grace_s = 5.0s`）

| 用户所选档位 (`target_duration`) | 预扣积分 (`estimated`) | 实际 MP4 时长 (`actual_duration_s`) | 命中结算档位 | 上报 `actual_credits_cost` | 服务端退还差额 (`task_settle_diff`) |
|---|---|---|---|---|---|
| `30s` 或 `60s` | `99` | 任意（如 `28s` / `58s`） | `<= 65s` → `99`（起步保底） | `None`（无差额不传） | `0`（直接 `settled`） |
| `120s` | `149` | `114.0s` 或 `123.5s` | `65s < d <= 125s` → `149` | `None`（达标/略超只退不补） | `0`（直接 `settled`） |
| `120s` | `149` | `63.2s`（含 5s 宽限内） | `<= 65s` → `99` | `99` | **`+50`**（实扣 `99`） |
| `180s` | `199` | `121.0s` | `65s < d <= 125s` → `149` | `149` | **`+50`**（实扣 `149`） |
| `180s` | `199` | `54.0s` | `<= 65s` → `99` | `99` | **`+100`**（实扣 `99`） |
| `300s` | `299` | `205.0s`（3 分 25 秒） | `185s < d <= 245s` → `249`（4min 中间档） | `249` | **`+50`**（实扣 `249`） |
| `300s` | `299` | `118.0s` | `65s < d <= 125s` → `149` | `149` | **`+150`**（实扣 `149`） |

#### 4. `htmlvideo-worker` 具体代码改动清单

1. **`html_utility/render.py`** — 新增 `probe_video_duration_s(output_path, logger, timeout_s=5.0) -> float | None`：
   ```python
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
               return None
           return val
       except Exception as exc:
           if logger:
               logger.warning("ffprobe duration exception path=%s err=%s", output_path, exc)
           return None
   ```

2. **`utility/file_delivery.py`** — `SyncJob` 与 `complete_sync_job` 透传 `actual_credits_cost`：
   - `SyncJob` 增加字段 `actual_credits_cost: Optional[int] = None`；
   - `complete_sync_job` 在 `ok=True` 分支调用：
     ```python
     update_task_status(
         logger, job.task_id, job.domain, TaskStatus.COMPLETE,
         uri=uri, actual_credits_cost=job.actual_credits_cost,
     )
     ```
     并在 `async_sync_complete` 日志中追加 `actual_credits_cost={job.actual_credits_cost}`。

3. **`htmlvideo_task.py`** — 渲染完成后校验产物、计算差额结算值并入队：
   - 入口将 `domain = normalize_domain(payload.get("domain", ""))`；
   - `step_render` 成功后校验 `os.path.isfile(output_path) and os.path.getsize(output_path) > 0`；
   - 调用 `actual_duration_s = probe_video_duration_s(output_path, logger)` 与 `resolve_video_settle_credits(domain, actual_duration_s, target_duration=target_duration_int)` 计算 `actual_credits_cost`（无差额时为 `None`）；
   - 打印统一结算审计日志并传入 `SyncJob(..., actual_credits_cost=actual_credits_cost)`；
   - 构建前通过 `common/sync_cmwk_common.sh video/htmlvideo-worker` 同步最新 `cmwk_common`。

---

## 5. 跨仓库平滑上线与联调顺序（零停机兼容）

结合 `caluma-userserver` 第 7.2 节上线步骤，双仓完整发布顺序如下：

### Step 1：数据库检查与 DDL 变更（`caluma-userserver` 侧）
1. 排查线上 `generate_records` 存量重复 `(task_id, domain)` 并清理；
2. 执行 `generate_records` 加字段 + `uk_generate_taskid_domain` 唯一索引 + `idx_generate_credits_status_created` 索引；
3. 创建 `caluma_credit_ledger` 积分流水表。

### Step 2：发布 `caluma-userserver`
1. 上线 `/inapi/generateadd` 行锁预扣事务、`/inapi/updatetask` 核销/退费/退差价事务、Stripe Webhook 行锁并发保护及僵尸任务巡检；
2. 确认 `/inapi/userinfo` 已返回 `total_credits` 与 `used_credits`；
3. 此时线上旧版 `uscm` 传 `credits_cost=0`（或未传），服务端走 `CreditStatus.NONE` 分支，现网流量 100% 无感兼容。

### Step 3：同步公共包并发布 `cm-worker` 各服务
1. 合入 `common/cmwk_common/` 改动（`credits_policy.py`、`userserver_producer.py`、`userserver_worker.py`）；
2. 执行 `common/sync_cmwk_common.sh` 同步至 `uscm` 及需要更新的 Worker 目录；
3. 先构建并滚动重启各业务 Worker（兼容可选 `actual_credits_cost` 及超时保护）；
4. 最后构建并发布 `uscm`（开启 `caluma.ai` 积分预检、预扣传参与 `dispatch` 失败即时回滚）。

### Step 4：后续新站点（如 `mogofun.com` / `aivoicelab.net`）开通积分时的标准变更顺序
1. **先下**：在 `caluma-userserver` 完成对应站点用户表积分字段迁移，并在 `_CREDIT_DOMAIN_HANDLERS` 注册该 `domain` 后发布上线；
2. **后上**：在 `cm-worker` 的 `common/cmwk_common/credits_policy.py` 中将该 `domain` 配置具体单价并将 `enabled` 置为 `True`，同步发布 `uscm`。

---

## 6. 联调与验收 Checklist

- [ ] **Domain 隔离**：`caluma.ai` 订阅用户按该站策略表准确计算积分；`mogofun.com` / `aivoicelab.net` 请求算得 `credits_cost == 0`，不会触发 `caluma-userserver` 的未注册积分站点拒单（`ret=1`）。
- [ ] **Domain 清洗**：请求体传入 `" Caluma.AI "` 或 `"www.caluma.ai"`，经 `normalize_domain` 后落库 `generate_records.domain` 与 Celery `payload["domain"]` 均为 `"caluma.ai"`。
- [ ] **计费参数完整性**：`/api/gensound` 传入 `num=3` 时预扣 `3 * 3 = 9` 积分（且无 `NameError`）；`/api/transcribe` 内部账号 `email="video_tts_transcribe"` 不扣积分、不报 Cookie 登录失效。
- [ ] **消除余额不足倒挂**：有效订阅用户当 `total_credits=100, used_credits=90`（剩 10 分）与 `used_credits=100`（剩 0 分）请求 99 分视频任务时，均稳定返回 `ret=21, msg="subscription limit exceeded"`，不会发生剩 0 分走免费额度白嫖、剩 10 分报错的倒挂。
- [ ] **并发防超扣与错误透传**：剩余 100 积分的用户并发提交 2 个 99 积分任务，1 个成功预扣（`ret=0`），另 1 个被服务端 `FOR UPDATE` 行锁拦截返回 `ret=21`，且 `uscm` 原样透传服务端 `ret=21` 与 `msg`。
- [ ] **超时幂等重放**：模拟 `/inapi/generateadd` 首次响应读超时触发 `post_generate_add` 同 `task_id` 重试，服务端命中 `uk_generate_taskid_domain` 幂等返回成功，`caluma_users.used_credits` 与 `caluma_credit_ledger` 仅扣减 1 次。
- [ ] **Broker 投递失败即时退分**：模拟 Redis 不可用导致 `dispatch` 抛异常，`uscm` 自动调 `/inapi/updatetask(failed)`，`generate_records.credits_status` 立即变为 `refunded`，用户余额即时恢复。
- [ ] **完成核销、差额退还与跨周期保护**：Worker 上报 `complete` 后状态变为 `settled`（传 `actual_credits_cost < credits_cost` 时自动退差价并记 `task_settle_diff`，且同样遵守先锁 `caluma_users` 后锁 `generate_records` 及 `credits_cycle_firstday` 同周期校验）；Worker 上报 `failed` 后同周期退分为 `refunded`，跨过期重订周期记为 `refund_skipped` 不污染新周期额度。
- [ ] **视频按实际时长退差价准确性**：
  - 用户选 `180s`（预扣 `199`）实际渲染 `62s`（5s 宽限内）→ 上报 `actual_credits_cost=99`，服务端退还 `100` 积分；
  - 用户选 `300s`（预扣 `299`）实际渲染 `205s` → 命中 `240s` 中间档上报 `actual_credits_cost=249`，服务端退还 `50` 积分；
  - 用户选 `120s`（预扣 `149`）实际渲染 `115s` 或 `123s` → 达标无差额，`actual_credits_cost=None`（不传该字段），服务端不产生碎额 `task_settle_diff` 流水；
  - `ffprobe` 不可用或探测异常时，安全降级按预扣额核销，不影响视频正常同步与 `complete` 交付。
