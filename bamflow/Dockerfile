# BambuStudio publishes Linux builds only as Ubuntu AppImages (amd64). On arm64 only its presets are used, slicing runs in
# the slicer service on an amd64 computer (same image, python -m app.remote).
FROM ubuntu:24.04 AS studio
ARG BAMBU_STUDIO_TAG=v02.09.02.65
ARG BAMBU_STUDIO_FILE=BambuStudio_ubuntu24.04-v02.09.02.65-20261208142859.AppImage
ARG BAMBU_STUDIO_SHA256=7a94fed5e851157dd6ec18877a7657dd6d6407284c592736d3144555ed5bc04c
ARG BAMBU_LICENSE_SHA256=57c8ff33c9c0cfc3ef00e650a1cc910d7ee479a8bc509f6c9209a7c2a11399d6
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates curl squashfs-tools
# The AppImage does not run on arm64: unpack its file system, which starts behind the ELF section headers.
RUN f=/tmp/bambustudio.AppImage \
    && curl -fsSL -o $f "https://github.com/bambulab/BambuStudio/releases/download/${BAMBU_STUDIO_TAG}/${BAMBU_STUDIO_FILE}" \
    && echo "${BAMBU_STUDIO_SHA256}  $f" | sha256sum -c - \
    && offset=$(( $(od -An -tu8 -j40 -N8 $f) + $(od -An -tu2 -j58 -N2 $f) * $(od -An -tu2 -j60 -N2 $f) )) \
    && only="" && if [ "$(dpkg --print-architecture)" != amd64 ]; then only=resources/profiles; fi \
    && unsquashfs -q -n -o $offset -d /opt/bambustudio $f $only \
    && rm $f
# The published image contains BambuStudio: AGPL-3.0 asks for the license text and the way to the source code.
RUN mkdir /opt/license && cd /opt/license \
    && curl -fsSL -o LICENSE "https://raw.githubusercontent.com/bambulab/BambuStudio/${BAMBU_STUDIO_TAG}/LICENSE" \
    && echo "${BAMBU_LICENSE_SHA256}  LICENSE" | sha256sum -c - \
    && printf '%s\n' "BambuStudio ${BAMBU_STUDIO_TAG}, Copyright Bambu Lab and contributors, license AGPL-3.0 (file LICENSE)." \
        "Program files unchanged from ${BAMBU_STUDIO_FILE} (arm64: only resources/profiles)." \
        "Added by BamFlow: flattened presets in resources/profiles/BBL/*_full, written by https://github.com/Manfi21/BamFlow (app/profiles.py)." \
        "Source code: https://github.com/bambulab/BambuStudio/tree/${BAMBU_STUDIO_TAG}" > SOURCE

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
COPY --from=studio /opt/license /usr/share/licenses/BambuStudio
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
