"""模型与预算配置的加载与校验（Provider Config）。

设计约束（来自 Phase 2 指令）：
- 模型名、地址、参数、超时、预算全部由配置管理，业务代码不得硬编码；
- 配置文件里只有密钥的**环境变量名**，没有密钥本体；
- 启动即校验，宁可起不来，也不要带病跑。

本模块只解析与校验，不发请求、不连数据库。
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

import yaml

ALLOWED_PROTOCOLS = {"openai_chat"}
ALLOWED_JITTER = {"full", "equal", "none"}
ALLOWED_ON_EXCEED = {"block", "warn"}
ALLOWED_MISSING_HOLIDAY = {"conservative_peak", "assume_working_day"}
ALLOWED_UNKNOWN_OUTCOME = {"read_timeout", "connection_reset_after_send"}
ENV_NAME_RE = re.compile(r"^[A-Z][A-Z0-9_]*$")

MAX_ATTEMPTS_HARD_CAP = 5


class ModelConfigError(RuntimeError):
    """配置非法。消息里只出现字段名，不出现密钥。"""


# ---------------------------------------------------------------- 数据结构

@dataclass(frozen=True)
class Timeouts:
    connect_s: float
    read_s: float
    total_s: float


@dataclass(frozen=True)
class RetryPolicy:
    max_attempts: int
    base_ms: int
    max_ms: int
    jitter: str


@dataclass(frozen=True)
class Limits:
    max_concurrency: int
    qps: float


@dataclass(frozen=True)
class ModelSpec:
    name: str
    context_limit: int
    max_output: int
    supports_json: bool
    default_params: Dict[str, Any]
    display_name: str = ""


@dataclass(frozen=True)
class ProviderConfig:
    name: str
    protocol: str
    base_url: str
    api_key_env: str
    allow_redirects: bool
    timeouts: Timeouts
    retry: RetryPolicy
    limits: Limits
    unknown_outcome_on: Tuple[str, ...]
    models: Dict[str, ModelSpec]

    def api_key(self, env: Optional[Dict[str, str]] = None) -> str:
        """按配置里的变量名取密钥。不缓存、不写日志。"""
        source = os.environ if env is None else env
        value = source.get(self.api_key_env, "")
        if not value:
            raise ModelConfigError(
                "环境变量 %s 未设置（供应商 %s 的密钥缺失）" % (self.api_key_env, self.name)
            )
        return value


@dataclass(frozen=True)
class BudgetConfig:
    scope: str
    daily_usd: float
    monthly_usd: float
    on_exceed: str
    reservation_ttl_minutes: int
    project_daily_usd: float = 1.0
    project_monthly_usd: float = 15.0


@dataclass(frozen=True)
class PricingConfig:
    currency: str
    peak_hours_utc: Tuple[Tuple[int, int], ...]
    peak_weekdays: Tuple[int, ...]
    holidays_file: str
    on_missing_holiday_data: str


@dataclass(frozen=True)
class ActiveModel:
    provider: str
    model: str
    source: str = "config"          # "config" | "env:UNSHELTERED_MODEL"
    deprecated_env: Tuple[str, ...] = ()


@dataclass(frozen=True)
class AppConfig:
    providers: Dict[str, ProviderConfig]
    budget: BudgetConfig
    pricing: PricingConfig
    active: ActiveModel
    source_path: str = field(default="")

    def resolve_active(self, env: Optional[Dict[str, str]] = None) -> ActiveModel:
        """返回最终生效的模型。

        规则（唯一权威来源 + 有限覆盖）：
        - 权威：config/models.yaml 的 active 段；
        - 覆盖：UNSHELTERED_MODEL（可选 UNSHELTERED_MODEL_PROVIDER）只能**选中已声明的模型**；
        - 任何无法解析的情况都抛错，不回退到别的模型；
        - active.deprecated_env 里列出的弃用变量，出现即报错（它们曾经是静默无效的死变量）。
        """
        source = os.environ if env is None else env

        for name in self.active.deprecated_env:
            if source.get(name, "").strip():
                raise ModelConfigError(
                    "%s 已弃用且不再生效（旧值 %r）：它曾经看似能改模型，其实是空转。"
                    "模型由 config/models.yaml 的 active 段决定；临时覆盖请用 UNSHELTERED_MODEL。"
                    % (name, source.get(name))
                )

        provider = source.get("UNSHELTERED_MODEL_PROVIDER", "").strip() or self.active.provider
        model = source.get("UNSHELTERED_MODEL", "").strip()
        if not model:
            return ActiveModel(provider=provider, model=self.active.model,
                               source=("env:UNSHELTERED_MODEL_PROVIDER"
                                       if provider != self.active.provider else "config"),
                               deprecated_env=self.active.deprecated_env)

        if model not in self.provider(provider).models:
            raise ModelConfigError(
                "UNSHELTERED_MODEL=%r 不是已声明的模型（供应商 %s 下可用：%s）。"
                "环境变量只能选择已声明的模型，不能创造新模型名。"
                % (model, provider, ",".join(sorted(self.provider(provider).models)))
            )
        return ActiveModel(provider=provider, model=model, source="env:UNSHELTERED_MODEL",
                           deprecated_env=self.active.deprecated_env)

    def provider(self, name: str) -> ProviderConfig:
        if name not in self.providers:
            raise ModelConfigError("未配置的供应商：%s（已配置：%s）" % (name, ",".join(self.providers)))
        return self.providers[name]

    def model(self, provider: str, model: str) -> ModelSpec:
        cfg = self.provider(provider)
        if model not in cfg.models:
            raise ModelConfigError(
                "供应商 %s 下没有模型 %s（可选：%s）" % (provider, model, ",".join(cfg.models))
            )
        return cfg.models[model]


# ---------------------------------------------------------------- 校验工具

def _require(data: Dict[str, Any], key: str, where: str) -> Any:
    if key not in data or data[key] in (None, ""):
        raise ModelConfigError("%s 缺少字段：%s" % (where, key))
    return data[key]


def _positive(value: Any, where: str, allow_zero: bool = False) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise ModelConfigError("%s 必须是数字，当前是 %r" % (where, value))
    if allow_zero:
        if number < 0:
            raise ModelConfigError("%s 不能为负" % where)
    elif number <= 0:
        raise ModelConfigError("%s 必须大于 0" % where)
    return number


def _int_in(value: Any, where: str, low: int, high: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise ModelConfigError("%s 必须是整数，当前是 %r" % (where, value))
    if not (low <= number <= high):
        raise ModelConfigError("%s 必须在 %d—%d 之间，当前是 %d" % (where, low, high, number))
    return number


def _choice(value: Any, where: str, allowed) -> str:
    text = str(value)
    if text not in allowed:
        raise ModelConfigError("%s 取值非法：%s（可选：%s）" % (where, text, ",".join(sorted(allowed))))
    return text


# ---------------------------------------------------------------- 解析

def _parse_timeouts(data: Dict[str, Any], where: str) -> Timeouts:
    connect = _positive(_require(data, "connect_s", where), where + ".connect_s")
    read = _positive(_require(data, "read_s", where), where + ".read_s")
    total = _positive(_require(data, "total_s", where), where + ".total_s")
    if read > total:
        raise ModelConfigError("%s: read_s 不能大于 total_s" % where)
    if connect > total:
        raise ModelConfigError("%s: connect_s 不能大于 total_s" % where)
    return Timeouts(connect_s=connect, read_s=read, total_s=total)


def _parse_retry(data: Dict[str, Any], where: str) -> RetryPolicy:
    attempts = _int_in(_require(data, "max_attempts", where), where + ".max_attempts",
                       1, MAX_ATTEMPTS_HARD_CAP)
    base = _int_in(_require(data, "base_ms", where), where + ".base_ms", 1, 60000)
    cap = _int_in(_require(data, "max_ms", where), where + ".max_ms", 1, 120000)
    if cap < base:
        raise ModelConfigError("%s: max_ms 不能小于 base_ms" % where)
    jitter = _choice(_require(data, "jitter", where), where + ".jitter", ALLOWED_JITTER)
    return RetryPolicy(max_attempts=attempts, base_ms=base, max_ms=cap, jitter=jitter)


def _parse_limits(data: Dict[str, Any], where: str) -> Limits:
    concurrency = _int_in(_require(data, "max_concurrency", where), where + ".max_concurrency", 1, 128)
    qps = _positive(_require(data, "qps", where), where + ".qps")
    return Limits(max_concurrency=concurrency, qps=qps)


def _parse_provider(name: str, data: Dict[str, Any]) -> ProviderConfig:
    where = "providers.%s" % name
    protocol = _choice(_require(data, "protocol", where), where + ".protocol", ALLOWED_PROTOCOLS)

    base_url = str(_require(data, "base_url", where)).strip().rstrip("/")
    if not base_url.startswith("https://"):
        raise ModelConfigError("%s.base_url 必须是 https://（当前 %s）" % (where, base_url))

    api_key_env = str(_require(data, "api_key_env", where)).strip()
    if not ENV_NAME_RE.match(api_key_env):
        # 常见错误：把密钥本体写进了配置
        raise ModelConfigError(
            "%s.api_key_env 必须是环境变量名（大写字母/数字/下划线），当前值不像变量名" % where
        )

    models_raw = _require(data, "models", where)
    if not isinstance(models_raw, dict) or not models_raw:
        raise ModelConfigError("%s.models 必须是非空映射" % where)

    models: Dict[str, ModelSpec] = {}
    for model_name, spec in models_raw.items():
        mwhere = "%s.models.%s" % (where, model_name)
        if not isinstance(spec, dict):
            raise ModelConfigError("%s 必须是映射" % mwhere)
        context_limit = int(_positive(_require(spec, "context_limit", mwhere), mwhere + ".context_limit"))
        max_output = int(_positive(_require(spec, "max_output", mwhere), mwhere + ".max_output"))
        if max_output >= context_limit:
            raise ModelConfigError("%s: max_output 必须小于 context_limit" % mwhere)
        supports_json = bool(spec.get("supports_json", False))
        default_params = spec.get("default_params", {}) or {}
        if not isinstance(default_params, dict):
            raise ModelConfigError("%s.default_params 必须是映射" % mwhere)
        if "thinking" in default_params:
            # 决策 6：thinking 按 prompt 配置，不允许全局默认
            raise ModelConfigError(
                "%s.default_params 不允许设置 thinking：thinking 必须由每个 prompt 决定" % mwhere
            )
        models[str(model_name)] = ModelSpec(
            name=str(model_name),
            context_limit=context_limit,
            max_output=max_output,
            supports_json=supports_json,
            default_params=dict(default_params),
            display_name=str(spec.get("display_name") or model_name),
        )

    unknown_outcome = data.get("unknown_outcome_on", []) or []
    for item in unknown_outcome:
        if str(item) not in ALLOWED_UNKNOWN_OUTCOME:
            raise ModelConfigError(
                "%s.unknown_outcome_on 含未知取值：%s" % (where, item)
            )

    return ProviderConfig(
        name=name,
        protocol=protocol,
        base_url=base_url,
        api_key_env=api_key_env,
        allow_redirects=bool(data.get("allow_redirects", False)),
        timeouts=_parse_timeouts(_require(data, "timeouts", where), where + ".timeouts"),
        retry=_parse_retry(_require(data, "retry", where), where + ".retry"),
        limits=_parse_limits(_require(data, "limits", where), where + ".limits"),
        unknown_outcome_on=tuple(str(x) for x in unknown_outcome),
        models=models,
    )


def _parse_budget(data: Dict[str, Any]) -> BudgetConfig:
    daily = _positive(_require(data, "daily_usd", "budget"), "budget.daily_usd")
    monthly = _positive(_require(data, "monthly_usd", "budget"), "budget.monthly_usd")
    if monthly < daily:
        raise ModelConfigError("budget.monthly_usd 不能小于 daily_usd")
    project_daily = _positive(data.get("project_daily_usd", 1.0), "budget.project_daily_usd")
    project_monthly = _positive(data.get("project_monthly_usd", 15.0), "budget.project_monthly_usd")
    if project_monthly < project_daily:
        raise ModelConfigError("budget.project_monthly_usd 不能小于 project_daily_usd")
    return BudgetConfig(
        scope=str(data.get("scope", "default")),
        daily_usd=daily,
        monthly_usd=monthly,
        on_exceed=_choice(_require(data, "on_exceed", "budget"), "budget.on_exceed", ALLOWED_ON_EXCEED),
        reservation_ttl_minutes=_int_in(
            data.get("reservation_ttl_minutes", 30), "budget.reservation_ttl_minutes", 1, 1440),
        project_daily_usd=project_daily,
        project_monthly_usd=project_monthly,
    )


def _parse_pricing(data: Dict[str, Any]) -> PricingConfig:
    hours_raw = _require(data, "peak_hours_utc", "pricing")
    if not isinstance(hours_raw, list) or not hours_raw:
        raise ModelConfigError("pricing.peak_hours_utc 必须是非空数组")
    hours: List[Tuple[int, int]] = []
    for pair in hours_raw:
        if not isinstance(pair, (list, tuple)) or len(pair) != 2:
            raise ModelConfigError("pricing.peak_hours_utc 每项必须是 [起, 止]")
        start = _int_in(pair[0], "pricing.peak_hours_utc[起]", 0, 24)
        end = _int_in(pair[1], "pricing.peak_hours_utc[止]", 0, 24)
        if start >= end:
            raise ModelConfigError("pricing.peak_hours_utc 区间起点必须小于终点：%r" % (pair,))
        hours.append((start, end))

    weekdays_raw = _require(data, "peak_weekdays", "pricing")
    if not isinstance(weekdays_raw, list):
        raise ModelConfigError("pricing.peak_weekdays 必须是数组")
    weekdays = tuple(_int_in(d, "pricing.peak_weekdays", 1, 7) for d in weekdays_raw)

    return PricingConfig(
        currency=_choice(_require(data, "currency", "pricing"), "pricing.currency", {"USD", "CNY"}),
        peak_hours_utc=tuple(hours),
        peak_weekdays=weekdays,
        holidays_file=str(_require(data, "holidays_file", "pricing")),
        on_missing_holiday_data=_choice(
            data.get("on_missing_holiday_data", "conservative_peak"),
            "pricing.on_missing_holiday_data", ALLOWED_MISSING_HOLIDAY),
    )


def _parse_active(data: Dict[str, Any], providers: Dict[str, ProviderConfig]) -> ActiveModel:
    raw = _require(data, "active", "配置")
    if not isinstance(raw, dict):
        raise ModelConfigError("active 必须是映射（provider / model）")
    provider = str(_require(raw, "provider", "active")).strip()
    model = str(_require(raw, "model", "active")).strip()
    deprecated = raw.get("deprecated_env", []) or []
    if not isinstance(deprecated, list) or any(not ENV_NAME_RE.match(str(x)) for x in deprecated):
        raise ModelConfigError("active.deprecated_env 必须是环境变量名数组")
    if provider not in providers:
        raise ModelConfigError("active.provider 指向未配置的供应商：%s" % provider)
    if model not in providers[provider].models:
        raise ModelConfigError(
            "active.model %r 未在 providers.%s.models 中声明（已声明：%s）"
            % (model, provider, ",".join(sorted(providers[provider].models))))
    return ActiveModel(provider=provider, model=model, source="config",
                       deprecated_env=tuple(str(x) for x in deprecated))


def load_models_config(path: str = "config/models.yaml") -> AppConfig:
    if not os.path.exists(path):
        raise ModelConfigError("找不到配置文件：%s" % path)
    with open(path, encoding="utf-8") as fh:
        try:
            raw = yaml.safe_load(fh)
        except yaml.YAMLError as exc:
            raise ModelConfigError("配置文件不是合法 YAML：%s" % exc) from None
    if not isinstance(raw, dict):
        raise ModelConfigError("配置文件顶层必须是映射")

    providers_raw = _require(raw, "providers", "配置")
    if not isinstance(providers_raw, dict) or not providers_raw:
        raise ModelConfigError("providers 必须是非空映射")
    providers = {name: _parse_provider(name, spec) for name, spec in providers_raw.items()}

    return AppConfig(
        providers=providers,
        budget=_parse_budget(_require(raw, "budget", "配置")),
        pricing=_parse_pricing(_require(raw, "pricing", "配置")),
        active=_parse_active(raw, providers),
        source_path=path,
    )


# ---------------------------------------------------------------- 节假日文件

@dataclass(frozen=True)
class HolidayYear:
    year: int
    data_complete: bool
    dates: Tuple[str, ...]
    workdays: Tuple[str, ...]
    source: str
    source_url: str
    version: int
    updated_at: str


@dataclass(frozen=True)
class Holidays:
    timezone: str
    years: Dict[int, HolidayYear]
    source_path: str = field(default="")

    def for_year(self, year: int) -> Optional[HolidayYear]:
        return self.years.get(year)


def load_holidays(path: str) -> Holidays:
    if not os.path.exists(path):
        raise ModelConfigError("找不到节假日文件：%s" % path)
    with open(path, encoding="utf-8") as fh:
        raw = yaml.safe_load(fh)
    if not isinstance(raw, dict) or "years" not in raw:
        raise ModelConfigError("节假日文件缺少 years")

    years: Dict[int, HolidayYear] = {}
    for key, entry in (raw.get("years") or {}).items():
        try:
            year = int(str(key))
        except ValueError:
            raise ModelConfigError("节假日文件的年份必须是数字：%r" % key)
        if not isinstance(entry, dict):
            raise ModelConfigError("节假日 %s 的条目必须是映射" % year)

        complete = bool(entry.get("data_complete", False))
        dates = tuple(str(d) for d in (entry.get("dates") or []))
        workdays = tuple(str(d) for d in (entry.get("workdays") or []))

        for value in dates + workdays:
            if not re.match(r"^\d{4}-\d{2}-\d{2}$", value):
                raise ModelConfigError("节假日 %s 的日期格式必须是 YYYY-MM-DD：%s" % (year, value))
        if len(set(dates)) != len(dates):
            raise ModelConfigError("节假日 %s 的 dates 有重复" % year)
        if set(dates) & set(workdays):
            raise ModelConfigError("节假日 %s 的某一天既放假又上班：%s"
                                   % (year, sorted(set(dates) & set(workdays))))

        if complete:
            # 标为"完整"就必须有依据，否则视为不可信
            for field_name in ("source", "source_url"):
                if not str(entry.get(field_name, "")).strip():
                    raise ModelConfigError(
                        "节假日 %s 标记 data_complete=true 但缺少 %s" % (year, field_name))
            if not dates:
                raise ModelConfigError("节假日 %s 标记 data_complete=true 但 dates 为空" % year)

        years[year] = HolidayYear(
            year=year,
            data_complete=complete,
            dates=dates,
            workdays=workdays,
            source=str(entry.get("source", "")),
            source_url=str(entry.get("source_url", "")),
            version=int(entry.get("version", 0)),
            updated_at=str(entry.get("updated_at", "")),
        )

    return Holidays(
        timezone=str(raw.get("timezone", "Asia/Shanghai")),
        years=years,
        source_path=path,
    )
