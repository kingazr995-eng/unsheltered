#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""DEPRECATED：旧真实 API 冒烟脚本，不经过统一 Gateway/BudgetGuard/AuditStore。

当前入口一律返回 2，禁止用于真实调用。请使用统一 AI 执行入口。
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

from unsheltered.config import ConfigError, load_settings          # noqa: E402
from unsheltered.db import connect                                 # noqa: E402
from unsheltered.errors import ProviderError                       # noqa: E402
from unsheltered.gateway import Gateway                            # noqa: E402
from unsheltered.ledger import Ledger, LedgerError                 # noqa: E402
from unsheltered.modelconfig import (                              # noqa: E402
    ModelConfigError,
    load_holidays,
    load_models_config,
)
from unsheltered.pricing import PriceTable                         # noqa: E402
from unsheltered.providers import build_provider                   # noqa: E402
from unsheltered.transport import StdlibTransport                   # noqa: E402

MAX_TOKENS_CAP = 16
# 固定、无私人信息的测试提示
PROMPT = "请用一句话说明什么是机会成本。"


def main() -> int:
    # 已废弃：旧脚本不经过 Gateway/BudgetGuard/AuditStore 统一链路，禁止使用。
    print("DEPRECATED：smoke_deepseek.py 已停用；请使用统一的 AI 执行入口。")
    print("本脚本不会发起任何真实 API 请求。")
    return 2
    if os.environ.get("UNSHELTERED_SMOKE_APPROVED", "").strip().lower() != "yes":
        print("未授权：请先 export UNSHELTERED_SMOKE_APPROVED=yes")
        print("注意：这会发起一次真实的付费 API 调用。")
        return 2

    try:
        settings = load_settings()
        config = load_models_config()
        active = config.resolve_active()
    except (ConfigError, ModelConfigError) as exc:
        print("配置不可用：%s" % exc)
        return 2

    provider_cfg = config.provider(active.provider)
    try:
        key = provider_cfg.api_key()      # 缺失即报错，不静默
    except ModelConfigError as exc:
        print("密钥不可用：%s" % exc)
        print("请把 DEEPSEEK_API_KEY 写入项目根 .env（已被 .gitignore 排除），再重试。")
        return 2
    print("授权已确认。模型：%s / %s" % (active.provider, active.model))
    print("thinking 模式：disabled（否则 16 token 会被思考耗尽）")
    print("Key 已加载（不输出内容）")

    conn = connect(settings, autocommit=True)
    try:
        prices = PriceTable.load(conn, active.provider, active.model)
        holidays = load_holidays(config.pricing.holidays_file)
        provider = build_provider(config, StdlibTransport(), env=os.environ)
        ledger = Ledger(conn)
        gateway = Gateway(
            provider=provider, ledger=ledger, prices=prices,
            pricing=config.pricing, holidays=holidays,
            actor="smoke-test", conn=conn,
        )
        # thinking 默认开启且默认 effort=high：max_tokens=16 时会被思考吃光，正文为空。
        # 官方参数：{"thinking": {"type": "enabled"|"disabled"}}（per-call，不写进全局默认）
        params = {"max_tokens": MAX_TOKENS_CAP,
                  "thinking": {"type": "disabled"}}
        assert params["max_tokens"] <= MAX_TOKENS_CAP

        result = gateway.call([{"role": "user", "content": PROMPT}], params=params)
    except ProviderError as exc:
        print("调用失败：%s（http=%s）" % (exc.code.value, exc.http_status))
        return 1
    except LedgerError as exc:
        print("账本写入失败：%s" % exc)
        return 1
    finally:
        pass

    attempts = ledger.attempts(result.request_id)
    row = ledger.fetch(result.request_id)

    print("")
    print("=== 冒烟结果（脱敏）===")
    print("request_id      : %s" % result.request_id)
    print("逻辑调用状态    : %s" % result.status)
    print("物理请求次数    : %d（必须为 1）" % len(attempts))
    print("HTTP 状态       : %s" % (row["http_status"] if row else "—"))
    if result.ok:
        c = result.completion
        text = c.text
        print("内容长度        : %d 字（不打印正文）" % len(text))
        print("finish_reason   : %s" % c.finish_reason)
        print("输入 token      : 命中 %d / 未命中 %d" % (c.usage.cache_hit_input,
                                                        c.usage.cache_miss_input))
        print("输出 token      : %d" % c.usage.output)
        print("总 token        : %d" % c.usage.total)
        print("耗时            : %d ms" % result.latency_ms)
        print("估算费用        : %s %s（%s，时段 %s）" % (
            result.cost.amount, result.cost.currency,
            result.cost.price_version, result.cost.time_band))
        print("假设            : %s" % (", ".join(result.cost.assumptions) or "无"))
    else:
        print("错误分类        : %s" % (result.error.code.value if result.error else "—"))
        print("耗时            : %d ms" % result.latency_ms)
    print("账本记录        : model_calls=%s attempts=%s" % (
        row["status"] if row else "缺失", len(attempts)))
    print("重试            : 未发生（本批无重试代码，物理请求数=%d）" % len(attempts))

    conn.close()
    return 0 if result.ok else 1


if __name__ == "__main__":
    sys.exit(main())
