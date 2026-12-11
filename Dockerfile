FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app

# git: the Code Agent reads repositories from a bare partial clone (never executes them).
RUN apt-get update \
 && apt-get install -y --no-install-recommends git ca-certificates \
 && rm -rf /var/lib/apt/lists/*

COPY pyproject.toml README.md ./
COPY harness ./harness
RUN pip install --no-cache-dir . \
 && useradd --system --uid 10001 --create-home harness

USER harness
ENTRYPOINT ["harness"]
CMD ["api"]
