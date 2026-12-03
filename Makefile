.PHONY: help venv install test test-quiet migrate status health up down logs env clean seed-check

PY := .venv/bin/python
PIP := .venv/bin/pip

help:
	@echo "UNSHELTERED · Phase 1"
	@echo ""
	@echo "  make env        从 .env.example 生成 .env（只做一次）"
	@echo "  make install    建虚拟环境并装依赖"
	@echo "  make test       跑全部测试（需要 pgserver，自动起内嵌 PG）"
	@echo "  make migrate    对 .env 指向的数据库执行迁移"
	@echo "  make status     查看迁移状态"
	@echo "  make health     连接检查 + 关键指标"
	@echo "  make up         启动 docker compose（本机未验证）"
	@echo "  make down       停止并保留数据卷"

env:
	@test -f .env || (cp .env.example .env && echo "已生成 .env，请填写密码后重试")
	@test -f .env && echo ".env 已存在"

venv:
	@test -d .venv || python3 -m venv .venv

install: venv
	$(PIP) install -q --upgrade pip
	$(PIP) install -q -r requirements-dev.txt
	@echo "依赖就绪"

test: install
	$(PY) -m pytest -v

test-quiet: install
	$(PY) -m pytest -q

migrate:
	$(PY) -m unsheltered migrate

status:
	$(PY) -m unsheltered status

health:
	$(PY) -m unsheltered health

seed-check:
	$(PY) scripts/gen_seed_disciplines.py
	@git diff --stat migrations/010_seed_disciplines.sql || true

up:
	docker compose up -d --build

down:
	docker compose down

logs:
	docker compose logs -f --tail=100

clean:
	rm -rf .venv data .pytest_cache
	find . -name __pycache__ -type d -prune -exec rm -rf {} +
