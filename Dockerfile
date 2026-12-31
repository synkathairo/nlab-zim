FROM ghcr.io/astral-sh/uv:python3.14-bookworm-slim

ENV UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/opt/nlab-zim/.venv \
    PYTHONDONTWRITEBYTECODE=1

RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates git \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /opt/nlab-zim
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --locked --no-dev --no-install-project
COPY build_nlab_zim.py ./

WORKDIR /work
ENTRYPOINT ["uv", "run", "--project", "/opt/nlab-zim", "--locked", "--no-sync", "/opt/nlab-zim/build_nlab_zim.py"]
CMD ["--clone", "--strict-assets", "--output", "/out/nlab.zim"]
