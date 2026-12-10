"""调 LiteLLM 的管理接口：列出虚拟密钥、改一把密钥的花费上限和每分钟次数。

管理密钥只放在后端的环境变量 LITELLM_MASTER_KEY 里，不出后端、不进日志。没配管理密钥时，
还能用应用自己的那把虚拟密钥查到它自己的预算和限流（只读）。

实测（LiteLLM v1.108.27-lts）：
- 预算用尽：HTTP 422，type 是 budget_exceeded，message 形如
  "Budget has been exceeded! Key=别名 (sk-...后四位) Current cost: 已花, Max budget: 上限"。
- 限流：HTTP 429，type 是 throttling_error，带 retry-after: 60，message 形如
  "Rate limit exceeded for api_key: 密钥的散列. Limit type: requests. Current limit: 3, Remaining: 0. ..."。
  限流窗口从设了限流之后的第一次调用起算，一分钟后整体清零。
- 花费上限配上周期（如 1d）后，到点自动清零；清零时刻按网关配置里的 timezone，缺省是 UTC。
"""

import os

import httpx

TRANSPORT = None  # 测试时换成 httpx.MockTransport
DURATIONS = {"1d": "每天", "7d": "每周", "30d": "每月", None: "不清零"}
FIELDS = ("max_budget", "budget_duration", "rpm_limit")


class GatewayAdminError(Exception):
    """管理接口调不通或不让调。status_code 是建议回给网页的 HTTP 状态。"""

    def __init__(self, status_code, detail):
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


def base_url():
    """管理接口的根地址：缺省由 LITELLM_BASE_URL 去掉末尾的 /v1 得到。"""
    explicit = os.getenv("LITELLM_ADMIN_URL", "").strip()
    if explicit:
        return explicit.rstrip("/")
    base = os.getenv("LITELLM_BASE_URL", "").strip().rstrip("/")
    return base.removesuffix("/v1")


def master_key():
    return os.getenv("LITELLM_MASTER_KEY", "").strip()


def app_key():
    return os.getenv("LITELLM_API_KEY", "").strip()


def configured():
    return bool(base_url() and master_key())


def _request(method, path, *, key, **options):
    if not base_url() or not key:
        raise GatewayAdminError(503, "后端没有配置网关地址或密钥")
    try:
        with httpx.Client(trust_env=False, timeout=10, transport=TRANSPORT) as client:
            response = client.request(method, base_url() + path,
                                      headers={"Authorization": "Bearer " + key}, **options)
    except httpx.HTTPError as exc:
        raise GatewayAdminError(502, f"连不上网关的管理接口：{type(exc).__name__}") from exc
    if response.status_code in (401, 403):
        raise GatewayAdminError(503, "网关不认这把密钥，请检查后端的 LITELLM_MASTER_KEY")
    if response.status_code >= 400:
        raise GatewayAdminError(502, f"网关管理接口返回 {response.status_code}：{_message(response)}")
    try:
        return response.json()
    except ValueError as exc:
        raise GatewayAdminError(502, "网关管理接口返回的不是 JSON") from exc


def _message(response):
    try:
        error = response.json().get("error", {})
        return str(error.get("message") if isinstance(error, dict) else error)[:300]
    except (ValueError, AttributeError):
        return response.text[:300]


def _shape(item, *, token=None):
    """只留网页要用的几列。key_name 是网关自己打过码的样子（sk-...后四位）。"""
    return {
        "token": token or item.get("token"),
        "key_name": item.get("key_name"),
        "alias": item.get("key_alias"),
        "spend": item.get("spend"),
        "max_budget": item.get("max_budget"),
        "budget_duration": item.get("budget_duration"),
        "budget_reset_at": item.get("budget_reset_at"),
        "rpm_limit": item.get("rpm_limit"),
        "tpm_limit": item.get("tpm_limit"),
        "models": item.get("models") or [],
        "blocked": bool(item.get("blocked")),
        "created_at": item.get("created_at"),
    }


def own_key():
    """应用自己那把虚拟密钥的预算和限流。用它自己就能查，不需要管理密钥。"""
    body = _request("GET", "/key/info", key=app_key())
    return _shape(body.get("info") or {}, token=body.get("key"))


def list_keys():
    """全部虚拟密钥。要管理密钥。"""
    keys, page = [], 1
    while page <= 20:
        body = _request("GET", "/key/list", key=master_key(),
                        params={"return_full_object": "true", "page": page, "size": 100})
        keys.extend(_shape(item) for item in body.get("keys") or [] if isinstance(item, dict))
        if page >= int(body.get("total_pages") or 1):
            break
        page += 1
    return keys


def update_limits(token, *, max_budget, budget_duration, rpm_limit):
    """改一把密钥的花费上限（美元）、清零周期和每分钟次数。None 表示不设。返回改后的样子。"""
    if budget_duration not in DURATIONS:
        raise GatewayAdminError(422, "清零周期只能是每天、每周、每月或不清零")
    if max_budget is not None and not 0 <= max_budget <= 10000:
        raise GatewayAdminError(422, "花费上限要在 0 到 10000 美元之间")
    if rpm_limit is not None and not 1 <= rpm_limit <= 100000:
        raise GatewayAdminError(422, "每分钟次数要在 1 到 100000 之间")
    body = _request("POST", "/key/update", key=master_key(), json={
        "key": token, "max_budget": max_budget, "budget_duration": budget_duration,
        "rpm_limit": rpm_limit,
    })
    return _shape(body, token=token)
