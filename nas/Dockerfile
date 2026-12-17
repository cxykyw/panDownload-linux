FROM python:3.12-alpine
WORKDIR /app
COPY app.py /app/app.py
ENV DATA_DIR=/data DOWNLOAD_DIR=/downloads PORT=8080 PYTHONUNBUFFERED=1
VOLUME ["/data", "/downloads"]
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=5s --retries=3 CMD wget -qO- http://127.0.0.1:8080/health || exit 1
CMD ["python3", "/app/app.py"]
