# ── 构建阶段 ──────────────────────────────────────────────────────────────────
FROM python:3.11-slim AS base

# 系统依赖：GDAL 运行时 + 构建工具（构建后移除）
RUN apt-get update && apt-get install -y --no-install-recommends \
    gdal-bin \
    libgdal-dev \
    libgeos-dev \
    libproj-dev \
    libpq-dev \
    gcc \
    g++ \
    curl \
    && rm -rf /var/lib/apt/lists/*

# 自动检测系统 GDAL 版本
RUN GDAL_VERSION=$(gdal-config --version) && \
    echo "GDAL_VERSION=${GDAL_VERSION}"

ENV CPLUS_INCLUDE_PATH=/usr/include/gdal
ENV C_INCLUDE_PATH=/usr/include/gdal

WORKDIR /app

# 安装 Python 依赖（分层缓存）
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt \
    && apt-get remove -y gcc g++ libgdal-dev \
    && apt-get autoremove -y \
    && rm -rf /var/lib/apt/lists/*

# 复制项目代码
COPY . .

# 创建数据目录
RUN mkdir -p /data/uploads /data/outputs

# 非 root 用户运行（安全最佳实践）
RUN adduser --disabled-password --gecos "" appuser && \
    chown -R appuser:appuser /app /data
USER appuser

# ── API 服务入口 ───────────────────────────────────────────────────────────────
FROM base AS api
EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "4"]

# ── Celery Worker 入口 ────────────────────────────────────────────────────────
FROM base AS worker
CMD ["celery", "-A", "app.workers.celery_app.celery_app", "worker", \
     "--loglevel=info", "--concurrency=4", "-Q", "vector_conversion,celery"]

# ── Flower 监控 ───────────────────────────────────────────────────────────────
FROM base AS flower
EXPOSE 5555
CMD ["celery", "-A", "app.workers.celery_app.celery_app", "flower", \
     "--port=5555", "--broker_api=http://redis:6379/0", \
     "--basic-auth=$FLOWER_BASIC_AUTH"]
