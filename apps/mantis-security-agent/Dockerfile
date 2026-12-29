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

# Install Trivy v0.77.0 with SHA-256 verification
ARG TARGETARCH
RUN case "${TARGETARCH:-amd64}" in \
         arm64|aarch64) \
           trivy_pkg="trivy_0.77.0_Linux-ARM64.tar.gz"; \
           trivy_sha="fd74c0251b136a68532f1cdbe38c3a52c2da1b4f11b0b81f643babfbc36ca595" ;; \
         *) \
           trivy_pkg="trivy_0.77.0_Linux-64bit.tar.gz"; \
           trivy_sha="c9504e6ff8184b91e8e7266c84ad8538f76347f1e5488e07cb083855883cd9a6" ;; \
       esac \
    && curl -fsSL -o /tmp/trivy.tar.gz "https://github.com/aquasecurity/trivy/releases/download/v0.77.0/${trivy_pkg}" \
    && echo "${trivy_sha}  /tmp/trivy.tar.gz" | sha256sum -c - \
    && tar -xz -C /usr/local/bin -f /tmp/trivy.tar.gz trivy \
    && rm -f /tmp/trivy.tar.gz \
    && chmod +x /usr/local/bin/trivy

ENV TRIVY_CACHE_DIR=/data/cache/trivy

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
RUN mkdir -p /data/cache /data/cache/trivy /data/cache/threat_models /data/reports /data/workspaces \
    && chmod +x /opt/mantis-security-agent/run.sh

ENTRYPOINT ["/opt/mantis-security-agent/run.sh"]
