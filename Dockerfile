FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

COPY requirements.txt .
RUN pip install -r requirements.txt

COPY src/ src/

RUN groupadd --gid 1000 mimicker \
    && useradd --uid 1000 --gid 1000 --no-create-home --shell /usr/sbin/nologin mimicker

# Mount config.toml here (e.g. a ConfigMap) and mnemonics under /etc/mimicker/keys
ENV MIMICKER_CONFIG=/etc/mimicker/config.toml

USER 1000:1000
EXPOSE 8000
CMD ["python", "-m", "src.main"]
