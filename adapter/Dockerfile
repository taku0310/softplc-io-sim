# Virtual Remote IO adapter (OpENer emulating an NX-EIC202).
# Build context: repository root, with adapter/third_party/OpENer populated
# (git submodule update --init).
#   docker build -f adapter/Dockerfile -t vrio-adapter .
# Behind a TLS-inspecting proxy, pass the proxy as a build arg and its CA as
# an optional secret:
#   docker build --build-arg HTTPS_PROXY=... --secret id=extra_ca,src=ca.crt ...

# Build stage: buildpack-deps already has gcc, make and patch; cmake comes
# from its pinned PyPI wheel (no apt needed).
FROM buildpack-deps:bookworm AS build
COPY adapter/docker/install_cmake.py /tmp/install_cmake.py
RUN --mount=type=secret,id=extra_ca,required=false \
    EXTRA_CA_FILE=/run/secrets/extra_ca python3 /tmp/install_cmake.py /usr/local \
 && cmake --version
COPY adapter/ /src/adapter/
RUN VRIO_BUILD_DIR=/tmp/vrio-build /src/adapter/build.sh /opt/vrio

FROM debian:bookworm-slim
COPY --from=build /opt/vrio/OpENer /opt/vrio/OpENer
WORKDIR /opt/vrio
EXPOSE 44818/tcp 44818/udp 2222/udp
CMD ["/opt/vrio/OpENer", "eth0"]
