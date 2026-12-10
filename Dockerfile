FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
# OCR Fiscal: Tesseract com português (leitura das notinhas fotografadas)
RUN apt-get update && apt-get install -y --no-install-recommends tesseract-ocr tesseract-ocr-por \
    && rm -rf /var/lib/apt/lists/*
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app ./app
COPY sql ./sql
COPY migrations ./migrations
COPY alembic.ini .
RUN useradd -r -u 1000 bpo && mkdir -p /dados/entrada_xml && chown -R bpo /dados
USER bpo
EXPOSE 8000
# Aplica as migrações (idempotente) e sobe a aplicação. PORT vem do provedor (Railway); padrão 8000.
CMD ["sh", "-c", "python -m app.cli init-db && exec uvicorn app.main:create_app --factory --host 0.0.0.0 --port ${PORT:-8000} --proxy-headers --forwarded-allow-ips='*'"]
