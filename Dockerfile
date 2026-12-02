# 公网演示部署镜像（Render 等）。只跑演示规则模式；不带 .env、不带 data/（运行时从 samples/ 播种）。
FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    AGENT_MODE=demo PUBLIC_DEMO=1 HOST=0.0.0.0 PORT=10000 \
    OCR_LANGS=chi_sim+kor+eng
RUN apt-get update && apt-get install -y --no-install-recommends \
        tesseract-ocr tesseract-ocr-chi-sim tesseract-ocr-kor \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
EXPOSE 10000
CMD ["python", "server.py"]
