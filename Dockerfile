FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app

COPY pyproject.toml README.md ./
COPY harness ./harness
RUN pip install --no-cache-dir . \
 && useradd --system --uid 10001 harness

USER harness
ENTRYPOINT ["harness"]
CMD ["api"]
