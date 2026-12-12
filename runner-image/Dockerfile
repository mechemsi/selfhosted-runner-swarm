# Stay on an Ubuntu LTS. The PHP packages baked in below (deb.sury.org, the
# same builds as the ondrej/php PPA) exist only for LTS releases: 26.10
# "stonking" has no PHP repository at all, so shivammathur/setup-php could not
# install PHP on it. Move to the next LTS (28.04) once sury publishes it.
FROM ubuntu:26.04@sha256:d66b366dac61b575bee2aef07e9c26e8070096fbe84a3d4d3eb0da069b5d76db

# Keeps the orchestrator's `docker image prune -a` from deleting this image
# while no runner container references it.
LABEL rorch.keep=true

ENV DEBIAN_FRONTEND=noninteractive

# Toolchain versions to pre-stage for actions/setup-* (avoids download on every run)
ARG NODE_VERSION=22.23.5
ARG PYTHON_VERSION=3.11.12

# Install dependencies for both runner modes.
RUN apt-get update && apt-get upgrade -y && apt-get install -y \
    curl \
    jq \
    git \
    unzip \
    tar \
    xz-utils \
    ca-certificates \
    gnupg \
    lsb-release \
    sudo \
    libatomic1 \
    python3-pip \
    && rm -rf /var/lib/apt/lists/*

# Install Docker CLI only
RUN install -m 0755 -d /etc/apt/keyrings \
    && curl -fsSL https://download.docker.com/linux/ubuntu/gpg | gpg --dearmor -o /etc/apt/keyrings/docker.gpg \
    && chmod a+r /etc/apt/keyrings/docker.gpg \
    && echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.gpg] \
       https://download.docker.com/linux/ubuntu $(lsb_release -cs) stable" \
       > /etc/apt/sources.list.d/docker.list \
    && apt-get update \
    && apt-get install -y docker-ce-cli \
    && rm -rf /var/lib/apt/lists/*

# Install GitHub CLI (needed by several workflows)
RUN curl -fsSL https://cli.github.com/packages/githubcli-archive-keyring.gpg \
        | dd of=/usr/share/keyrings/githubcli-archive-keyring.gpg \
    && echo "deb [arch=$(dpkg --print-architecture) signed-by=/usr/share/keyrings/githubcli-archive-keyring.gpg] \
       https://cli.github.com/packages stable main" \
       > /etc/apt/sources.list.d/github-cli.list \
    && apt-get update \
    && apt-get install -y gh \
    && rm -rf /var/lib/apt/lists/*

# Point the agent and setup-* actions at the shared toolcache. Without these the
# agent uses _work/_tool and every job downloads its toolchain again. The
# orchestrator also passes them at spawn, so older images get them too.
ENV RUNNER_TOOL_CACHE=/opt/hostedtoolcache \
    AGENT_TOOLSDIRECTORY=/opt/hostedtoolcache

# ── Pre-stage Node for actions/setup-node ────────────────────────────────────
# Stored in /opt/toolcache-staging; entrypoint copies to /opt/hostedtoolcache
# (which is a bind-mount from the host) on first boot.
RUN <<'EOF'
set -eu
node_dir="/opt/toolcache-staging/node/${NODE_VERSION}/x64"
tmp_dir="$(mktemp -d)"
export PATH="$node_dir/bin:$PATH"
export npm_config_cache="$tmp_dir/cache"

mkdir -p "$node_dir"
curl -fsSL "https://nodejs.org/dist/v${NODE_VERSION}/node-v${NODE_VERSION}-linux-x64.tar.xz" -o "$tmp_dir/node.tar.xz"
tar -xJf "$tmp_dir/node.tar.xz" --strip-components=1 -C "$node_dir"

# Node 22 and npm 10 still ship cross-spawn 7.0.6 (CVE-2026-137199).
# Replace affected bundled dependencies within npm's supported major ranges.
npm install --global --prefix="$node_dir" --ignore-scripts --no-audit --no-fund npm@10.9.11
npm_modules="$node_dir/lib/node_modules/npm/node_modules"
set -- cross-spawn@7.1.2 brace-expansion@2.1.8 ip-address@10.7.7 picomatch@4.0.7 tar@7.5.24
for spec in "$@"; do
    name="${spec%@*}"
    version="${spec##*@}"
    npm pack --ignore-scripts --pack-destination "$tmp_dir" --silent "$spec"
    # Keep nested dependencies such as cross-spawn's version of which.
    find "$npm_modules/$name" -mindepth 1 -maxdepth 1 ! -name node_modules -exec rm -rf {} +
    tar -xzf "$tmp_dir/$name-$version.tgz" --strip-components=1 -C "$npm_modules/$name"
    test "$(node -p 'require(process.argv[1]).version' "$npm_modules/$name/package.json")" = "$version"
done

cross_spawn_version="$(node -p 'require(process.argv[1]).version' "$npm_modules/cross-spawn/package.json")"
printf '7.1.0\n%s\n' "$cross_spawn_version" | sort -V -C
test "$(node --version)" = "v${NODE_VERSION}"
test "$(npm --version)" = 10.9.11
test "$(npx --version)" = 10.9.11
printf '%s\n' "npm@$(npm --version)" "$@" > "$node_dir/.rorch-revision"
touch "${node_dir}.complete"
rm -rf "${tmp_dir:?}"
EOF

# Make pre-staged Node.js the default system node
RUN ln -sf "/opt/toolcache-staging/node/${NODE_VERSION}/x64/bin/node" /usr/local/bin/node \
    && ln -sf "/opt/toolcache-staging/node/${NODE_VERSION}/x64/bin/npm" /usr/local/bin/npm \
    && ln -sf "/opt/toolcache-staging/node/${NODE_VERSION}/x64/bin/npx" /usr/local/bin/npx

# ── Pre-stage Python for actions/setup-python ────────────────────────────────
# Build minimal Python from source into toolcache layout.
# OpenSSL 4 makes ASN1_STRING opaque. Use the public accessors in Python 3.11.
RUN apt-get update && apt-get install -y \
        build-essential zlib1g-dev libffi-dev libssl-dev \
        libbz2-dev libreadline-dev libsqlite3-dev liblzma-dev \
    && curl -fsSL "https://www.python.org/ftp/python/${PYTHON_VERSION}/Python-${PYTHON_VERSION}.tar.xz" \
       | tar -xJ -C /tmp \
    && cd "/tmp/Python-${PYTHON_VERSION}" \
    && sed -i \
        -e 's/name->d.ip->length/ASN1_STRING_length(name->d.ip)/g' \
        -e 's/unsigned char \*p = name->d.ip->data/const unsigned char *p = ASN1_STRING_get0_data(name->d.ip)/g' \
        -e 's/(char \*)uri->data/(const char *)ASN1_STRING_get0_data(uri)/g' \
        -e 's/uri->length/ASN1_STRING_length(uri)/g' Modules/_ssl.c \
    && ./configure --prefix="/opt/toolcache-staging/Python/${PYTHON_VERSION}/x64" \
                   --enable-optimizations --with-lto --with-ensurepip=install \
    && make -j"$(nproc)" \
    && make install \
    && "/opt/toolcache-staging/Python/${PYTHON_VERSION}/x64/bin/python3" -c "import _hashlib, ssl" \
    && ln -sf pip3 "/opt/toolcache-staging/Python/${PYTHON_VERSION}/x64/bin/pip" \
    && ln -sf python3 "/opt/toolcache-staging/Python/${PYTHON_VERSION}/x64/bin/python" \
    && rm -rf "/tmp/Python-${PYTHON_VERSION}" \
    && touch "/opt/toolcache-staging/Python/${PYTHON_VERSION}/x64.complete" \
    && rm -rf /var/lib/apt/lists/*
# build-essential (installed above to compile Python) is deliberately kept: CI
# jobs need a C toolchain — Go's -race/cgo, node-gyp, Python C-extensions.

# ── Make pre-staged Python 3.11 the default system python ───────────────────
# Symlink the pre-staged 3.11 into /usr/local/bin to keep the default for jobs.
RUN ln -sf "/opt/toolcache-staging/Python/${PYTHON_VERSION}/x64/bin/python3" /usr/local/bin/python3 \
    && ln -sf "/opt/toolcache-staging/Python/${PYTHON_VERSION}/x64/bin/python" /usr/local/bin/python \
    && ln -sf "/opt/toolcache-staging/Python/${PYTHON_VERSION}/x64/bin/pip3" /usr/local/bin/pip3 \
    && ln -sf "/opt/toolcache-staging/Python/${PYTHON_VERSION}/x64/bin/pip" /usr/local/bin/pip

# ── Install common CI tools globally ────────────────────────────────────────
# setuptools first: Python 3.11's ensurepip installs setuptools 65.5.0, which
# carries three HIGH advisories (CVE-2022-40897, CVE-2024-6345, CVE-2025-47273).
# 80.10.2 fixes those and vendors patched wheel/jaraco.context; it is the last
# 80.x, kept on that line because 82 drops pkg_resources, which CI jobs may
# still import.
RUN /usr/local/bin/pip install --no-cache-dir "setuptools==80.10.2" \
    && /usr/local/bin/pip install --no-cache-dir ruff pyright \
    && ln -sf "/opt/toolcache-staging/Python/${PYTHON_VERSION}/x64/bin/ruff" /usr/local/bin/ruff \
    && ln -sf "/opt/toolcache-staging/Python/${PYTHON_VERSION}/x64/bin/pyright" /usr/local/bin/pyright

# ── PHP for shivammathur/setup-php ───────────────────────────────────────────
# PHP 8.3, 8.4 and 8.5 with the extensions our workflows use, so setup-php finds
# them installed and skips apt (it took 25 minutes per job from Launchpad on
# 2026-11-23). See install-php.sh. php-versions is copied first so a PHP patch
# bump rebuilds this layer instead of reusing the cached, older PHP.
COPY php-versions install-php.sh sury-php.asc /tmp/php/
RUN bash /tmp/php/install-php.sh /tmp/php/php-versions /tmp/php/sury-php.asc && rm -rf /tmp/php

# Create runner user. uid/gid 1000: the orchestrator's tmpfs work dir is
# mounted with uid=1000,gid=1000 (docker_client.RUNNER_UID).
#
# No docker group here. The socket's GID differs per host, so the entrypoint
# reads it from /var/run/docker.sock at start (as root), adds `runner` to a group
# with that GID and drops to `runner`. One published image works on every host;
# rorch.docker_gid=runtime tells the orchestrator not to rebuild it per host.
# The base image reserves uid/gid 1000 for its default ubuntu account.
RUN userdel --remove ubuntu \
    && useradd --uid 1000 --user-group -m -s /bin/bash runner \
    && test "$(id -g runner)" -eq 1000 \
    && usermod -aG sudo runner \
    && echo "runner ALL=(ALL) NOPASSWD:ALL" >> /etc/sudoers
LABEL rorch.docker_gid=runtime

# Declared here, after the toolchain layers, on purpose: an ARG/ENV change
# invalidates the cache of every instruction that follows it. Declared at the
# top, each agent bump (or each pinned older agent) recompiled Python from
# source and wrote a full duplicate set of layers to the host disk. Here, all
# versions share every layer above and only the agent download differs.
#
# Runner agent version. An ARG so a pool can pin an older agent:
#   docker build --build-arg RUNNER_VERSION=2.328.0 -t gh-runner:2.328.0 .
# Must be >= 2.327 for Node24-runtime actions (shivammathur/setup-php@v2 and
# the current actions/* releases); older agents fail with
# "'using: node24' is not supported".
ARG RUNNER_VERSION=2.338.2
ENV RUNNER_VERSION=${RUNNER_VERSION}

# Stamped so the orchestrator (and `docker image inspect`) can tell which agent
# version a tag actually contains.
LABEL rorch.runner_version=${RUNNER_VERSION}

# Download GitHub Actions runner.
# The agent's bundled Node runtimes (externals/node20, externals/node24) only
# execute JavaScript actions; the agent never calls their npm/npx. That npm
# copy was the source of most of the image's CRITICAL/HIGH findings (tar,
# brace-expansion, minimatch, ...) and it is not on a job's PATH, so it is
# removed. Jobs use the npm of the Node staged above, which is kept current.
WORKDIR /home/runner/actions-runner
RUN curl -o runner.tar.gz -L \
    "https://github.com/actions/runner/releases/download/v${RUNNER_VERSION}/actions-runner-linux-x64-${RUNNER_VERSION}.tar.gz" \
    && tar xzf runner.tar.gz \
    && rm runner.tar.gz \
    && rm -rf externals/node*/lib/node_modules/npm \
              externals/node*/bin/npm externals/node*/bin/npx \
    && ./bin/installdependencies.sh \
    && chown -R runner:runner /home/runner

# gitea-runner: pools with provider gitea start this instead of the GitHub agent.
ARG GITEA_RUNNER_VERSION=5.3.0
ARG GITEA_RUNNER_XZ_SHA256=6ff7c09b57a6fea7e6848080d0c338c7d2f3b99c7939a48e45ed376752d65bb9
RUN curl -fsSL -o /tmp/gitea-runner.xz \
      "https://gitea.com/gitea/runner/releases/download/v${GITEA_RUNNER_VERSION}/gitea-runner-${GITEA_RUNNER_VERSION}-linux-amd64.xz" \
    && echo "${GITEA_RUNNER_XZ_SHA256}  /tmp/gitea-runner.xz" | sha256sum -c - \
    && xz -d /tmp/gitea-runner.xz \
    && install -m 0755 /tmp/gitea-runner /usr/local/bin/gitea-runner \
    && rm -f /tmp/gitea-runner

COPY entrypoint.sh /entrypoint.sh
COPY --chmod=0755 toolcache.sh /usr/local/bin/rorch-toolcache.sh
COPY --chmod=0755 main-trusted-entrypoint.sh /main-trusted-entrypoint.sh
# 0755, not `chmod +x`. COPY preserves the host file's mode, and `+x` only adds
# the execute bit — a host file at 0600 becomes 0711, which bash cannot run as
# the non-root `runner` user because executing a script also requires *read*
# permission. That fails at spawn with "/entrypoint.sh: Permission denied" and
# the runner dies before registering. Set the mode absolutely so the image does
# not depend on the checkout's permissions.
RUN chmod 0755 /entrypoint.sh

# Ordinary runners use the host socket. The trusted entrypoint alone starts dockerd.
RUN apt-get update \
    && apt-get install -y --no-install-recommends docker-ce docker-buildx-plugin docker-compose-plugin \
    && rm -rf /var/lib/apt/lists/*

# Starts as root on purpose: the entrypoint joins the socket's group, then
# re-executes itself as `runner` (setpriv, from util-linux in the base image).
# The agent itself never runs as root; config.sh refuses to.
WORKDIR /home/runner/actions-runner

ENTRYPOINT ["/entrypoint.sh"]
