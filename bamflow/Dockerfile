# BambuStudio publishes Linux builds only as Ubuntu AppImages (amd64). On arm64 only its presets are used, slicing runs in
# the slicer service on an amd64 computer (same image, python -m app.remote).
FROM ubuntu:24.04 AS studio
ARG BAMBU_STUDIO_URL=https://github.com/bambulab/BambuStudio/releases/download/v02.09.02.65/BambuStudio_ubuntu24.04-v02.09.02.65-20261208142859.AppImage
ARG BAMBU_STUDIO_SHA256=7a94fed5e851157dd6ec18877a7657dd6d6407284c592736d3144555ed5bc04c
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates curl squashfs-tools
# The AppImage does not run on arm64: unpack its file system, which starts behind the ELF section headers.
RUN f=/tmp/bambustudio.AppImage \
    && curl -fsSL -o $f "${BAMBU_STUDIO_URL}" \
    && echo "${BAMBU_STUDIO_SHA256}  $f" | sha256sum -c - \
    && offset=$(( $(od -An -tu8 -j40 -N8 $f) + $(od -An -tu2 -j58 -N2 $f) * $(od -An -tu2 -j60 -N2 $f) )) \
    && only="" && if [ "$(dpkg --print-architecture)" != amd64 ]; then only=resources/profiles; fi \
    && unsquashfs -q -n -o $offset -d /opt/bambustudio $f $only \
    && rm $f

FROM ubuntu:24.04

ARG THREE_VERSION=0.188.0
ARG THREE_SHA256=6a831e501974e52888e996ef7f02dd6e4d964e469717f3171249a14049d8b8d9

ENV DEBIAN_FRONTEND=noninteractive \
    LANG=C.UTF-8

RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates curl python3 python3-venv \
    && rm -rf /var/lib/apt/lists/*

# Runtime libraries of the bambu-studio binary
RUN if [ "$(dpkg --print-architecture)" = amd64 ]; then apt-get update \
    && apt-get install -y --no-install-recommends \
        libgtk-3-0t64 libwebkit2gtk-4.1-0 libgstreamer1.0-0 libgstreamer-plugins-base1.0-0 \
        libgl1 libegl1 libfontconfig1 libdbus-1-3 libwayland-client0 libwayland-server0 \
    && rm -rf /var/lib/apt/lists/*; fi

COPY --from=studio /opt/bambustudio /opt/bambustudio
RUN if [ -e /opt/bambustudio/AppRun ]; then /opt/bambustudio/AppRun --help > /dev/null; fi

# 3D preview in the web UI; .gz files are served to browsers that accept them
RUN curl -fsSL -o /tmp/three.tgz "https://registry.npmjs.org/three/-/three-${THREE_VERSION}.tgz" \
    && echo "${THREE_SHA256}  /tmp/three.tgz" | sha256sum -c - \
    && mkdir /opt/three \
    && tar xzf /tmp/three.tgz -C /opt/three --strip-components=2 package/build/three.core.js package/build/three.module.js \
    && tar xzf /tmp/three.tgz -C /opt/three --strip-components=4 \
        package/examples/jsm/controls/OrbitControls.js package/examples/jsm/loaders/STLLoader.js \
    && tar xzf /tmp/three.tgz -C /opt/three --strip-components=1 package/LICENSE \
    && gzip -k /opt/three/*.js \
    && rm /tmp/three.tgz

WORKDIR /app
COPY requirements.txt /app/
RUN python3 -m venv /venv && /venv/bin/pip install --no-cache-dir -r requirements.txt

COPY config.yaml CHANGELOG.md bamflow-card.js /app/
COPY app /app/app
COPY tests /app/tests
# Flattened system presets in <type>_full/, where the CLI resolves presets of 3MF projects.
RUN /venv/bin/python -m app.profiles /opt/bambustudio/resources/profiles

CMD ["/venv/bin/python", "-m", "app.main"]
