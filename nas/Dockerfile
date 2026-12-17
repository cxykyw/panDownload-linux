FROM alpine:3.20
WORKDIR /app
RUN apk add --no-cache python3 && addgroup -g 1000 -S gezi && adduser -u 1000 -S -G gezi gezi
COPY --chown=gezi:gezi app.py providers.py ui.py /app/
ENV DATA_DIR=/data DOWNLOAD_DIR=/downloads PORT=8080 PYTHONUNBUFFERED=1
RUN mkdir -p /data /downloads && chown -R gezi:gezi /data /downloads
VOLUME ["/data", "/downloads"]
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=5s --start-period=5s --retries=3 CMD wget -qO- http://127.0.0.1:8080/health || exit 1
USER gezi
CMD ["python3", "/app/app.py"]
