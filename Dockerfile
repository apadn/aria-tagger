# Aria 音乐刮削器 —— x86_64 (linux/amd64) 镜像
# 构建：docker build --platform linux/amd64 -t ghcr.io/apadn/aria-tagger:latest .
# 国内网络可加：--build-arg BASE_IMAGE=docker.1ms.run/library/python:3.11-slim

ARG BASE_IMAGE=python:3.11-slim
ARG PIP_INDEX_URL=https://pypi.org/simple
ARG APP_VERSION=1.2.10
FROM ${BASE_IMAGE}

ARG PIP_INDEX_URL
ARG APP_VERSION

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    TZ=Asia/Shanghai \
    ARIA_HOST=0.0.0.0 \
    ARIA_PORT=8008 \
    ARIA_DATA_DIR=/data \
    ARIA_MUSIC_DIR=/music \
    ARIA_IN_DOCKER=1 \
    ARIA_SEED_DEMO=1

WORKDIR /app

COPY requirements.txt ./
RUN pip install --no-cache-dir -i "${PIP_INDEX_URL}" -r requirements.txt

COPY core ./core
COPY web ./web
COPY server.py seed.py ./

RUN mkdir -p /data /music

EXPOSE 8008
VOLUME ["/data"]

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8008/api/state', timeout=4).status==200 else 1)"

LABEL org.opencontainers.image.title="Aria Music Tagger" \
      org.opencontainers.image.description="苹果风本地音乐刮削器：元数据 / 封面 / 歌词，多源匹配 + AI 助手" \
      org.opencontainers.image.version="${APP_VERSION}" \
      org.opencontainers.image.source="https://github.com/apadn/aria-tagger"

CMD ["python", "server.py"]
