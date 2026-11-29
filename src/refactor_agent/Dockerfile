FROM eclipse-temurin:21-jdk-jammy

# Install Python 3 + git + curl
RUN apt-get update && apt-get install -y --no-install-recommends \
    python3 python3-pip python3-venv git curl \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Install Python dependencies
COPY pyproject.toml ./
COPY src ./src
COPY policies ./policies
RUN python3 -m venv /opt/venv \
    && /opt/venv/bin/pip install --no-cache-dir --upgrade pip \
    && /opt/venv/bin/pip install --no-cache-dir -e .

ENV PATH="/opt/venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    MCP_HOST=0.0.0.0 \
    MCP_PORT=8095

# Mount target repositories at /workspaces
VOLUME ["/workspaces"]

EXPOSE 8095

CMD ["refactor-agent", "serve", "--host", "0.0.0.0", "--port", "8095"]
