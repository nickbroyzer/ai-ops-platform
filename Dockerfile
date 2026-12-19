# Harbor Supply MCP server. One image for every target:
# AWS Lambda (through the Lambda Web Adapter extension), Kubernetes, Azure Container Apps.
#
# Base: Alpine (musl) instead of Debian (D40). Same Python 3.14, far fewer OS packages, so far fewer
# vulnerability findings. Every compiled dependency in uv.lock ships a musllinux wheel, so nothing is built from source.

FROM ghcr.io/astral-sh/uv:0.14.0 AS uv

FROM python:3.14-alpine3.25 AS build
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-group agent --no-install-project
COPY src ./src
RUN uv sync --locked --no-dev --no-group agent --no-editable

FROM python:3.14-alpine3.25
# Lambda Web Adapter: turns Lambda invocations into HTTP requests to the app on port 8080.
# It is a statically linked binary, so it runs on musl. Outside Lambda it is never started, so the same image runs anywhere.
COPY --from=public.ecr.aws/awsguru/aws-lambda-adapter:1.1.0 /lambda-adapter /opt/extensions/lambda-adapter
# The running server never needs pip; leaving it in only adds packages (and findings) to the image.
# apk upgrade: the python:alpine image can lag Alpine's own security fixes (first CI scan: 10 fixable High findings in busybox and sqlite-libs).
RUN apk upgrade --no-cache \
    && adduser -S -D -H -u 10001 harbor \
    && python -m pip uninstall -y pip \
    && rm -rf /usr/local/lib/python3.14/ensurepip/_bundled /usr/local/bin/pip /usr/local/bin/pip3 /usr/local/bin/pip3.14
COPY --from=build --chown=harbor:harbor /app/.venv /app/.venv
ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    HARBOR_MCP_HOST=0.0.0.0 \
    HARBOR_MCP_PORT=8080 \
    AWS_LWA_PORT=8080 \
    AWS_LWA_READINESS_CHECK_PATH=/healthz
USER 10001
EXPOSE 8080
CMD ["harbor-mcp"]
