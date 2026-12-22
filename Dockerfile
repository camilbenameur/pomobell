FROM python:3.12-slim

RUN pip install --no-cache-dir uv==0.13.15
WORKDIR /app
COPY pyproject.toml uv.lock README.md LICENSE ./
COPY src ./src
RUN uv sync --frozen --no-dev --no-editable

RUN useradd --system pomobell && mkdir /data && chown pomobell /data
USER pomobell
VOLUME /data
ENV PATH="/app/.venv/bin:$PATH" POMOBELL_DB=/data/pomobell.db
ENTRYPOINT ["pomobell"]
