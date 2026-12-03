"""Provider Config：配置加载与校验的测试。

重点：
- 仓库里自带的配置必须能加载（否则 Phase 2 启动即失败）；
- 各种错配置必须**在启动时**报错，而不是等到调用时；
- 业务代码里不允许出现模型名（第 3 条要求）；
- 密钥只认环境变量名，配置文件里不许出现密钥本体。
"""
from __future__ import annotations

import os

import pytest
import yaml

from unsheltered import modelconfig

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MODELS_YAML = os.path.join(ROOT, "config", "models.yaml")
HOLIDAYS_YAML = os.path.join(ROOT, "config", "holidays.yaml")


# ---------------------------------------------------------------- 自带配置

def test_shipped_config_loads():
    cfg = modelconfig.load_models_config(MODELS_YAML)
    assert "deepseek" in cfg.providers
    provider = cfg.provider("deepseek")
    assert provider.protocol == "openai_chat"
    assert provider.base_url == "https://api.deepseek.com"
    assert provider.api_key_env == "DEEPSEEK_API_KEY"
    assert provider.retry.max_attempts == 3
    assert provider.retry.jitter == "full"
    assert cfg.pricing.peak_hours_utc == ((1, 4), (6, 10))
    assert cfg.pricing.peak_weekdays == (1, 2, 3, 4, 5)
    assert cfg.budget.on_exceed == "block"
    assert cfg.budget.daily_usd == 2.00


def test_shipped_config_has_the_model_the_api_actually_accepts():
    """官方当前模型标识是 deepseek-flash；Phase 1 的 deepseek-chat 已过时。"""
    cfg = modelconfig.load_models_config(MODELS_YAML)
    spec = cfg.model("deepseek", "deepseek-flash")
    assert spec.supports_json is True
    assert spec.max_output < spec.context_limit


def test_shipped_config_forbids_global_thinking_default():
    """决策 6：thinking 按 prompt 配置，出现全局默认即报错。"""
    cfg = modelconfig.load_models_config(MODELS_YAML)
    for provider in cfg.providers.values():
        for spec in provider.models.values():
            assert "thinking" not in spec.default_params


def test_env_example_points_at_the_authoritative_config():
    """模型选择不再由 .env 决定，样例里必须写明这一点。"""
    path = os.path.join(ROOT, ".env.example")
    with open(path, encoding="utf-8") as fh:
        text = fh.read()
    assert "config/models.yaml" in text
    assert "UNSHELTERED_MODEL=" in text
    assert "deepseek-chat" not in text


# ---------------------------------------------------------------- 硬编码检查

def test_no_model_name_in_business_code():
    """不变量：业务代码里不得出现模型 ID 与 API 端点。

    边界（Batch 1 起）：
    - `providers/` 下是厂商适配器，出现厂商名是**合法的**（文件名就叫 deepseek.py）；
    - 但即便在适配器里，模型 ID（deepseek-flash）与端点域名也必须来自配置；
    - 业务层（providers/ 之外）连厂商名都不允许出现。
    """
    model_id = "deepseek-flash"
    endpoint = "api.deepseek.com"
    offenders = []
    for dirpath, _, filenames in os.walk(os.path.join(ROOT, "src")):
        in_providers = os.sep + "providers" + os.sep in dirpath + os.sep
        for name in filenames:
            if not name.endswith(".py"):
                continue
            full = os.path.join(dirpath, name)
            rel = os.path.relpath(full, ROOT)
            with open(full, encoding="utf-8") as fh:
                content = fh.read()
            forbidden = [model_id, endpoint, "DEEPSEEK_MODEL"]
            if not in_providers:
                forbidden.append("deepseek")
            for needle in forbidden:
                if needle in content:
                    offenders.append("%s 含 %r" % (rel, needle))
    assert not offenders, "业务代码里出现了模型标识或端点：%s" % offenders


# ---------------------------------------------------------------- 错配置

def _write(tmp_path, mutate):
    with open(MODELS_YAML, encoding="utf-8") as fh:
        data = yaml.safe_load(fh)
    mutate(data)
    path = os.path.join(tmp_path, "models.yaml")
    with open(path, "w", encoding="utf-8") as fh:
        yaml.safe_dump(data, fh, allow_unicode=True)
    return path


def test_api_key_env_that_looks_like_a_key_is_rejected(tmp_path):
    """把密钥写进配置是最常见的泄漏方式，必须在加载时拦住。"""
    def mutate(data):
        data["providers"]["deepseek"]["api_key_env"] = "sk-1234567890abcdef"

    with pytest.raises(modelconfig.ModelConfigError) as exc:
        modelconfig.load_models_config(_write(tmp_path, mutate))
    assert "环境变量名" in str(exc.value)
    assert "sk-1234567890abcdef" not in str(exc.value)


def test_http_base_url_is_rejected(tmp_path):
    def mutate(data):
        data["providers"]["deepseek"]["base_url"] = "http://api.example.com"

    with pytest.raises(modelconfig.ModelConfigError) as exc:
        modelconfig.load_models_config(_write(tmp_path, mutate))
    assert "https" in str(exc.value)


def test_attempt_cap_is_enforced(tmp_path):
    def mutate(data):
        data["providers"]["deepseek"]["retry"]["max_attempts"] = 9

    with pytest.raises(modelconfig.ModelConfigError) as exc:
        modelconfig.load_models_config(_write(tmp_path, mutate))
    assert "max_attempts" in str(exc.value)


def test_global_thinking_default_is_rejected(tmp_path):
    def mutate(data):
        data["providers"]["deepseek"]["models"]["deepseek-flash"]["default_params"]["thinking"] = True

    with pytest.raises(modelconfig.ModelConfigError) as exc:
        modelconfig.load_models_config(_write(tmp_path, mutate))
    assert "thinking" in str(exc.value)


def test_unknown_outcome_setting_is_validated(tmp_path):
    def mutate(data):
        data["providers"]["deepseek"]["unknown_outcome_on"] = ["socket_weirdness"]

    with pytest.raises(modelconfig.ModelConfigError) as exc:
        modelconfig.load_models_config(_write(tmp_path, mutate))
    assert "unknown_outcome_on" in str(exc.value)


def test_monthly_budget_must_cover_daily(tmp_path):
    def mutate(data):
        data["budget"]["daily_usd"] = 100
        data["budget"]["monthly_usd"] = 10

    with pytest.raises(modelconfig.ModelConfigError) as exc:
        modelconfig.load_models_config(_write(tmp_path, mutate))
    assert "monthly_usd" in str(exc.value)


def test_peak_hour_range_must_increase(tmp_path):
    def mutate(data):
        data["pricing"]["peak_hours_utc"] = [[10, 6]]

    with pytest.raises(modelconfig.ModelConfigError) as exc:
        modelconfig.load_models_config(_write(tmp_path, mutate))
    assert "peak_hours_utc" in str(exc.value)


def test_read_timeout_cannot_exceed_total(tmp_path):
    def mutate(data):
        data["providers"]["deepseek"]["timeouts"]["read_s"] = 300
        data["providers"]["deepseek"]["timeouts"]["total_s"] = 60

    with pytest.raises(modelconfig.ModelConfigError):
        modelconfig.load_models_config(_write(tmp_path, mutate))


def test_max_output_must_be_smaller_than_context(tmp_path):
    def mutate(data):
        data["providers"]["deepseek"]["models"]["deepseek-flash"]["max_output"] = 2000000

    with pytest.raises(modelconfig.ModelConfigError):
        modelconfig.load_models_config(_write(tmp_path, mutate))


# ---------------------------------------------------------------- 密钥读取

def test_api_key_comes_from_environment_and_never_appears_in_errors():
    cfg = modelconfig.load_models_config(MODELS_YAML)
    provider = cfg.provider("deepseek")

    with pytest.raises(modelconfig.ModelConfigError) as exc:
        provider.api_key(env={})
    assert provider.api_key_env in str(exc.value)
    assert "sk-" not in str(exc.value)

    assert provider.api_key(env={provider.api_key_env: "test-key"}) == "test-key"


def test_unknown_provider_and_model_are_rejected():
    cfg = modelconfig.load_models_config(MODELS_YAML)
    with pytest.raises(modelconfig.ModelConfigError):
        cfg.provider("openai")
    with pytest.raises(modelconfig.ModelConfigError):
        cfg.model("deepseek", "gpt-4")


# ---------------------------------------------------------------- 节假日

def test_shipped_holidays_are_honest_about_incompleteness():
    """空占位必须标 data_complete=false，不能让计价误以为有数据。"""
    holidays = modelconfig.load_holidays(HOLIDAYS_YAML)
    year = holidays.for_year(2026)
    assert year is not None
    assert year.data_complete is False
    assert year.dates == ()


def test_complete_year_requires_source(tmp_path):
    bad = {
        "schema_version": 1,
        "timezone": "Asia/Shanghai",
        "years": {"2026": {"data_complete": True, "dates": ["2026-01-01"],
                           "workdays": [], "source": "", "source_url": ""}},
    }
    path = os.path.join(tmp_path, "holidays.yaml")
    with open(path, "w", encoding="utf-8") as fh:
        yaml.safe_dump(bad, fh, allow_unicode=True)
    with pytest.raises(modelconfig.ModelConfigError) as exc:
        modelconfig.load_holidays(path)
    assert "source" in str(exc.value)


def test_duplicate_and_conflicting_dates_are_rejected(tmp_path):
    base = {"schema_version": 1, "timezone": "Asia/Shanghai", "years": {}}

    dup = dict(base)
    dup["years"] = {"2026": {"data_complete": False,
                             "dates": ["2026-10-01", "2026-10-01"], "workdays": []}}
    path = os.path.join(tmp_path, "dup.yaml")
    with open(path, "w", encoding="utf-8") as fh:
        yaml.safe_dump(dup, fh, allow_unicode=True)
    with pytest.raises(modelconfig.ModelConfigError):
        modelconfig.load_holidays(path)

    conflict = dict(base)
    conflict["years"] = {"2026": {"data_complete": False,
                                  "dates": ["2026-10-01"], "workdays": ["2026-10-01"]}}
    path2 = os.path.join(tmp_path, "conflict.yaml")
    with open(path2, "w", encoding="utf-8") as fh:
        yaml.safe_dump(conflict, fh, allow_unicode=True)
    with pytest.raises(modelconfig.ModelConfigError) as exc:
        modelconfig.load_holidays(path2)
    assert "既放假又上班" in str(exc.value)


# ---------------------------------------------------------------- 模型选择：权威来源与覆盖

def test_active_model_comes_from_config():
    cfg = modelconfig.load_models_config(MODELS_YAML)
    active = cfg.resolve_active(env={})
    assert active.provider == "deepseek"
    assert active.model == "deepseek-flash"
    assert active.source == "config"


def _two_model_config(tmp_path):
    """在临时配置里声明第二个模型，用于验证覆盖逻辑。"""
    with open(MODELS_YAML, encoding="utf-8") as fh:
        data = yaml.safe_load(fh)
    data["providers"]["deepseek"]["models"]["deepseek-flash-lite"] = {
        "context_limit": 128000, "max_output": 4096,
        "supports_json": True, "default_params": {"max_tokens": 2048},
    }
    path = os.path.join(tmp_path, "models-two.yaml")
    with open(path, "w", encoding="utf-8") as fh:
        yaml.safe_dump(data, fh, allow_unicode=True)
    return path


def test_env_can_select_a_declared_model(tmp_path):
    cfg = modelconfig.load_models_config(_two_model_config(tmp_path))
    active = cfg.resolve_active(env={"UNSHELTERED_MODEL": "deepseek-flash-lite"})
    assert active.model == "deepseek-flash-lite"
    assert active.source == "env:UNSHELTERED_MODEL"


def test_env_cannot_invent_a_model(tmp_path):
    """覆盖只能选中已声明的模型；写错必须报错，不能静默回退。"""
    cfg = modelconfig.load_models_config(_two_model_config(tmp_path))
    with pytest.raises(modelconfig.ModelConfigError) as exc:
        cfg.resolve_active(env={"UNSHELTERED_MODEL": "gpt-5"})
    message = str(exc.value)
    assert "gpt-5" in message
    assert "deepseek-flash" in message, "报错必须列出可用模型"


def test_env_with_empty_value_falls_back_to_config():
    cfg = modelconfig.load_models_config(MODELS_YAML)
    assert cfg.resolve_active(env={"UNSHELTERED_MODEL": "   "}).model == "deepseek-flash"


def test_deprecated_deepseek_model_env_raises():
    """死变量的处理：报错而不是静默忽略（旧行为就是静默无效）。"""
    cfg = modelconfig.load_models_config(MODELS_YAML)
    with pytest.raises(modelconfig.ModelConfigError) as exc:
        cfg.resolve_active(env={"DEEPSEEK_MODEL": "deepseek-flash"})
    message = str(exc.value)
    assert "DEEPSEEK_MODEL" in message
    assert "UNSHELTERED_MODEL" in message


def test_missing_active_section_is_rejected(tmp_path):
    def mutate(data):
        data.pop("active")

    with pytest.raises(modelconfig.ModelConfigError) as exc:
        modelconfig.load_models_config(_write(tmp_path, mutate))
    assert "active" in str(exc.value)


def test_active_pointing_at_undeclared_model_is_rejected(tmp_path):
    def mutate(data):
        data["active"]["model"] = "not-declared"

    with pytest.raises(modelconfig.ModelConfigError) as exc:
        modelconfig.load_models_config(_write(tmp_path, mutate))
    assert "active.model" in str(exc.value)


def test_active_pointing_at_unknown_provider_is_rejected(tmp_path):
    def mutate(data):
        data["active"]["provider"] = "openai"

    with pytest.raises(modelconfig.ModelConfigError) as exc:
        modelconfig.load_models_config(_write(tmp_path, mutate))
    assert "active.provider" in str(exc.value)


def test_env_example_no_longer_declares_the_dead_variable():
    with open(os.path.join(ROOT, ".env.example"), encoding="utf-8") as fh:
        text = fh.read()
    assert "DEEPSEEK_MODEL=" not in text, "死变量必须从样例中移除"
    assert "UNSHELTERED_MODEL=" in text
