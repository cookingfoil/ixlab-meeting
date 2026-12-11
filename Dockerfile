# RTX 5090(Blackwell)은 CUDA 12.8 이상 + CTranslate2 4.5 이상이 필요
FROM nvidia/cuda:12.8.1-cudnn-runtime-ubuntu24.04

ENV DEBIAN_FRONTEND=noninteractive PYTHONUNBUFFERED=1 TZ=Asia/Seoul
RUN apt-get update && apt-get install -y --no-install-recommends python3 python3-pip ffmpeg tzdata \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /srv
COPY requirements.txt .
RUN pip3 install --no-cache-dir --break-system-packages -r requirements.txt
COPY app ./app

EXPOSE 8000
# 워커가 프로세스 안에서 돌아서 worker는 1개로 고정
CMD ["python3", "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers", "--forwarded-allow-ips", "*"]
