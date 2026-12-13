FROM --platform=$BUILDPLATFORM golang:1.27.5-bookworm AS gitleaks-builder
ARG TARGETARCH
RUN mkdir -p /out && git clone --branch v8.30.1 --depth 1 https://github.com/gitleaks/gitleaks.git /src \
    && cd /src \
    && go get \
        github.com/klauspost/compress@v1.20.2 \
        golang.org/x/crypto@latest \
        golang.org/x/sys@latest \
        golang.org/x/text@latest \
        github.com/ulikunitz/xz@latest \
        github.com/nwaples/rardecode/v2@latest \
    && go mod tidy \
    && case "${TARGETARCH:-amd64}" in \
         aarch64) goarch=arm64 ;; \
         *) goarch="${TARGETARCH:-amd64}" ;; \
       esac \
    && CGO_ENABLED=0 GOOS=linux GOARCH="${goarch}" go build -ldflags='-s -w -X github.com/zricethezav/gitleaks/v8/version.Version=v8.30.1' -o /out/gitleaks .

FROM debian:bookworm-slim

ENV LANG=C.UTF-8
ENV DEBIAN_FRONTEND=noninteractive
ENV PATH="/opt/venv/bin:$PATH"

# Install system dependencies and static analysis tools
RUN apt-get update && apt-get upgrade -y && apt-get install -y --no-install-recommends \
    python3 \
    python3-venv \
    git \
    curl \
    jq \
    tar \
    util-linux \
    procps \
    ca-certificates \
    shellcheck \
    && rm -rf /var/lib/apt/lists/*

# Copy Gitleaks v8.30.1 built from source with Go 1.27.5 + patched Go modules
COPY --from=gitleaks-builder /out/gitleaks /usr/local/bin/gitleaks
RUN chmod +x /usr/local/bin/gitleaks

# Install Hadolint (amd64) with SHA-256 verification
RUN curl -fsSL -o /usr/local/bin/hadolint https://github.com/hadolint/hadolint/releases/download/v2.12.0/hadolint-Linux-x86_64 \
    && echo "56de6d5e5ec427e17b74fa48d51271c7fc0d61244bf5c90e828aab8362d55010  /usr/local/bin/hadolint" | sha256sum -c - \
    && chmod +x /usr/local/bin/hadolint

# Set up Python virtual environment
RUN python3 -m venv /opt/venv

# Install Python requirements
WORKDIR /opt/mantis-security-agent
COPY requirements.txt .
RUN pip install --no-cache-dir --upgrade pip setuptools \
    && pip install --no-cache-dir -r requirements.txt \
    && pip uninstall -y pip

# Copy application source code
COPY . /opt/mantis-security-agent/

# Set up runtime directories
RUN mkdir -p /data/cache /data/reports /data/workspaces \
    && chmod +x /opt/mantis-security-agent/run.sh

ENTRYPOINT ["/opt/mantis-security-agent/run.sh"]
