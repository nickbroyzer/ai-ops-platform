# Harbor Supply MCP server. One image for every target:
# AWS Lambda (through the Lambda Web Adapter extension), Kubernetes, Azure Container Apps.

FROM ghcr.io/astral-sh/uv:0.14.0 AS uv

FROM python:3.14-slim AS build
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-group agent --no-install-project
COPY src ./src
RUN uv sync --locked --no-dev --no-group agent --no-editable

FROM python:3.14-slim
# Lambda Web Adapter: turns Lambda invocations into HTTP requests to the app on port 8080.
# Outside Lambda it is never started, so the same image runs anywhere.
COPY --from=public.ecr.aws/awsguru/aws-lambda-adapter:1.1.0 /lambda-adapter /opt/extensions/lambda-adapter
RUN useradd --system --uid 10001 --no-create-home harbor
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
