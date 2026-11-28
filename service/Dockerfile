# Virtual Remote IO service (shared memory <-> Modbus TCP).
# Build context: repository root.
#   docker build -f service/Dockerfile -t vrio-service .
# Behind a TLS-inspecting proxy, pass its CA as an optional secret:
#   docker build --secret id=extra_ca,src=ca.crt -f service/Dockerfile -t vrio-service .
FROM python:3.12-slim
WORKDIR /app
COPY pyproject.toml ./
COPY service/ service/
COPY tools/ tools/
RUN --mount=type=secret,id=extra_ca,required=false \
    if [ -s /run/secrets/extra_ca ]; then \
      cat /etc/ssl/certs/ca-certificates.crt /run/secrets/extra_ca > /tmp/ca.pem; \
      export PIP_CERT=/tmp/ca.pem; \
    fi; \
    pip install --no-cache-dir . && rm -f /tmp/ca.pem
EXPOSE 502/tcp
# As PID 1 the default SIGTERM disposition is ignored. SIGINT has Python's own
# handler: asyncio.run() cancels the tasks and the process exits at once.
STOPSIGNAL SIGINT
# CMD, not ENTRYPOINT: the compose files give the full command
# (python -m vrio_service --conf ... --csv ...).
CMD ["python", "-m", "vrio_service"]
