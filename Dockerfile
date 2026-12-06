FROM python:3.12-slim
WORKDIR /app
COPY app.py ./
COPY static ./static
# the server starts as root only to give the data folder to this user (see drop_privileges in app.py)
ENV PYTHONUNBUFFERED=1 APP_UID=1000 APP_GID=1000
RUN mkdir -p /app/data && chown 1000:1000 /app/data
VOLUME /app/data
EXPOSE 8080
HEALTHCHECK --interval=60s --timeout=5s --start-period=20s \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/healthz', timeout=4)"
CMD ["python", "app.py"]
