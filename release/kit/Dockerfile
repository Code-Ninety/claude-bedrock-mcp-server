# Image of a Python MCP server that speaks over standard input and output.
# The build context is the folder with the finished wheel, nothing else.
# Base: python:3.13-slim-trixie (3.13.18), a list with linux/amd64 and linux/arm64.
FROM python:3.13-slim-trixie@sha256:8ecf205d1da0963036b80808e1d91b2a92c6eb305ecf9e663b5b4934e33d0f1f AS build
ARG PACKAGE
ARG EXTRAS=""
COPY *.whl /wheels/
RUN set -eu; \
    python -m venv --without-pip /opt/venv; \
    wheel="$(ls /wheels/*.whl)"; \
    python -m pip --python /opt/venv/bin/python install \
        --no-cache-dir --disable-pip-version-check --only-binary=:all: \
        "${wheel}${EXTRAS:+[${EXTRAS}]}"; \
    python -m pip --python /opt/venv/bin/python check; \
    test -x "/opt/venv/bin/${PACKAGE}"; \
    ln -s "/opt/venv/bin/${PACKAGE}" /opt/venv/bin/start-server

FROM python:3.13-slim-trixie@sha256:8ecf205d1da0963036b80808e1d91b2a92c6eb305ecf9e663b5b4934e33d0f1f
ENV PATH=/opt/venv/bin:$PATH \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1
RUN useradd --uid 10001 --user-group --no-log-init --create-home --shell /usr/sbin/nologin app
COPY --from=build /opt/venv /opt/venv
WORKDIR /home/app
USER 10001:10001
ENTRYPOINT ["start-server"]
