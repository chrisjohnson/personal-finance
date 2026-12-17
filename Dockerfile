# personal-finance / plaid-beangulp: the web app, the fetch/recompute CLI and the nightly jobs, as one image.
#
# CODE ONLY. The household's data (config/, state/, out/, the credentials) is never baked in: it lives on a volume mounted at
# /data (BEANGULP_DATA_DIR) and the credentials come from the environment. See README.md "The privacy model".
#
#   docker build -t personal-finance .
#   docker run --rm -p 8899:8899 -v "$PWD/mydata:/data" -e PLAID_CLIENT_ID=... personal-finance
#
# Runs as an unprivileged user (uid/gid 1000) and works with a read-only root filesystem (give it a writable /tmp and /data).
# age 1.4.0 from the upstream release (sha256 pinned): Debian's package is 1.2 at best and cannot encrypt to a post-quantum (age1pq1...) recipient.
FROM python:3.12-slim AS age
ARG AGE_VERSION=1.4.0
ARG AGE_SHA256=63d2f666efd5456eff86c956449ecb322f2b6eb6c5a5af4714ebb318650867cd
RUN apt-get update && apt-get install -y --no-install-recommends curl ca-certificates \
    && curl -fsSL -o /tmp/age.tgz "https://github.com/FiloSottile/age/releases/download/v${AGE_VERSION}/age-v${AGE_VERSION}-linux-amd64.tar.gz" \
    && echo "${AGE_SHA256}  /tmp/age.tgz" | sha256sum -c - \
    && tar -xzf /tmp/age.tgz --strip-components=1 -C /usr/local/bin age/age

FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    BEANGULP_DATA_DIR=/data \
    BEANGULP_ALLOWED_ENVS=sandbox

# age: the deployment's nightly backup job encrypts the data directory with it (to a public recipient key, so the job itself
# cannot read old backups). tar is already in the base image.
COPY --from=age /usr/local/bin/age /usr/local/bin/age

WORKDIR /app/apps/plaid-beangulp

COPY apps/plaid-beangulp/requirements.txt ./requirements.txt
# PyYAML is the app's only hard dependency; pdfplumber is for statement-PDF import (the deep-history path).
RUN pip install --no-cache-dir -r requirements.txt "pdfplumber>=0.11,<1"

# repo_root() (apps/plaid-beangulp/beangulp_plaid/config.py) looks for reference/ and src/ above the app.
COPY reference /app/reference
COPY src /app/src
COPY apps/plaid-beangulp /app/apps/plaid-beangulp

RUN groupadd --gid 1000 pfin \
    && useradd --uid 1000 --gid 1000 --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin pfin \
    && mkdir -p /data && chown 1000:1000 /data
USER 1000:1000

EXPOSE 8899
CMD ["python", "-m", "beangulp_plaid", "serve", "--port", "8899", "--bind", "0.0.0.0"]
