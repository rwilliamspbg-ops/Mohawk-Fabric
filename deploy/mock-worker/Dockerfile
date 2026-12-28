FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1
WORKDIR /app
COPY main.py /app/main.py
RUN useradd --system --uid 10001 mockworker
USER mockworker
EXPOSE 9000
HEALTHCHECK --interval=10s --timeout=3s --retries=3 \
  CMD python3 -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:9000/health', timeout=2)" || exit 1
ENTRYPOINT ["python3", "/app/main.py", "--host", "0.0.0.0", "--port", "9000"]