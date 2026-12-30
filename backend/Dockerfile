FROM python:3.11-slim AS base

# LightGBM 运行时依赖 OpenMP 库（slim 镜像不含 libgomp，import 即 OSError）
# WeasyPrint PDF 渲染依赖 pango/gdk-pixbuf；Noto Sans CJK 打包进镜像
# （docs/10 §5 中文 PDF 无缺字 —— T7.4）
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
       libgomp1 \
       libpango-1.0-0 libpangocairo-1.0-0 libgdk-pixbuf-2.0-0 \
       fonts-noto-cjk \
    && rm -rf /var/lib/apt/lists/*

# 修复镜像自带 pip/setuptools CVE（docs/licenses-report.md §1；setuptools>=83 = PYSEC-2026-3447 修复版）
RUN pip install --no-cache-dir -U pip "setuptools>=83.0.0"

WORKDIR /app

# 依赖层（利用构建缓存）；PIP_INDEX_URL 可在网络受限环境覆盖为镜像源
# T-FIX：改用带哈希的锁文件安装（--require-hashes），杜绝 pyproject 范围约束下的
# 依赖漂移——celery 5.7 发布后 kombu 要求 redis>=6.4 而项目锁 ~=5.0，导致 worker
# 启动即崩溃。更新依赖：uv pip compile pyproject.toml --universal --generate-hashes
# [--extra dev] --output-file requirements*.lock.txt
ARG PIP_INDEX_URL=https://pypi.org/simple
COPY requirements-prod.lock.txt ./
# 先仅安装依赖（不含 dev；测试镜像用 --target dev）
RUN pip install --no-cache-dir --index-url ${PIP_INDEX_URL} --require-hashes -r requirements-prod.lock.txt

FROM base AS dev
COPY requirements.lock.txt ./
RUN pip install --no-cache-dir --index-url ${PIP_INDEX_URL} --require-hashes -r requirements.lock.txt

FROM base AS prod
COPY app ./app
COPY alembic ./alembic
COPY alembic.ini ./
# 非 root 运行（docs/21 §6）
RUN useradd -r -u 10001 cdap && chown -R cdap /app
USER cdap
EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "2"]
