# UNSHELTERED 后端镜像
# 生产用 pgvector/pgvector:pg16 作为数据库；这个镜像只跑 Python 侧。
FROM python:3.11-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

# 先装依赖，利用层缓存
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY src/ ./src/
COPY migrations/ ./migrations/
COPY scripts/ ./scripts/

ENV PYTHONPATH=/app/src

# 不用 root 跑
RUN useradd --create-home --uid 10001 appuser \
    && chown -R appuser:appuser /app
USER appuser

# 默认动作：跑迁移。Phase 2 会加一个常驻的 api 服务。
ENTRYPOINT ["python", "-m", "unsheltered"]
CMD ["migrate"]
