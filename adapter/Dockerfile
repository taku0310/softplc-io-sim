# Virtual Remote IO adapter (OpENer emulating an NX-EIC202).
# Build context: repository root, with adapter/third_party/OpENer populated
# (git submodule update --init).
#   docker build -f adapter/Dockerfile -t vrio-adapter .
FROM debian:bookworm AS build
RUN apt-get update \
 && apt-get install -y --no-install-recommends build-essential cmake patch \
 && rm -rf /var/lib/apt/lists/*
COPY adapter/ /src/adapter/
RUN VRIO_BUILD_DIR=/tmp/vrio-build /src/adapter/build.sh /opt/vrio

FROM debian:bookworm-slim
COPY --from=build /opt/vrio/OpENer /opt/vrio/OpENer
WORKDIR /opt/vrio
EXPOSE 44818/tcp 44818/udp 2222/udp
CMD ["/opt/vrio/OpENer", "eth0"]
