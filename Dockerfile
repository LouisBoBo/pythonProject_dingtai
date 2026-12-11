# 鼎泰 MES · 设备 AI 诊断服务（独立镜像，不依赖其它项目）
FROM python:3.12-slim

WORKDIR /app

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    APP_HOST=0.0.0.0 \
    APP_PORT=8000 \
    ALARM_DATA_HOME=/data

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app

EXPOSE 8000

# 告警账本、去噪状态与入站 token；用命名卷或宿主机目录挂载
VOLUME ["/data"]

# 生产不启用 --reload；ROOT_PATH 供子路径反代（如 /dingtai-api）
CMD ["sh", "-c", "uvicorn app.main:app --host ${APP_HOST:-0.0.0.0} --port ${APP_PORT:-8000} --root-path ${ROOT_PATH:-}"]
