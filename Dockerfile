FROM python:3.12-slim
WORKDIR /app
ENV PYTHONUNBUFFERED=1 TWIGGY_DB=/data/twiggy.db
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
RUN mkdir -p /data
EXPOSE 8000
CMD ["sh", "-c", "uvicorn app.asgi:app --host 0.0.0.0 --port ${PORT:-8000}"]
