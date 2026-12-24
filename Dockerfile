FROM python:3.12-slim
WORKDIR /srv/audit
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 AUDIT_DATA_DIR=/data
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt && useradd -u 10001 -m audit && mkdir /data && chown audit /data
COPY . .
USER audit
CMD ["python","-m","uvicorn","service:api","--host","0.0.0.0","--port","8010","--workers","1","--no-access-log"]
