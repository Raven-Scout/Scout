# Scout's MCP server, serving one delegate mirror from GitHub (docs/mcp-server.md), or several people's
# (`accounts` as the container's command: docs/hosting.md).
# Build from this folder: docker build -t scout-mcp . (or `fly deploy`, which reads fly.toml here).
FROM python:3.12-slim

RUN apt-get update \
 && apt-get install -y --no-install-recommends git ca-certificates ripgrep \
 && rm -rf /var/lib/apt/lists/* \
 && useradd --create-home --uid 10001 scout \
 && install -d -o scout -g scout -m 0700 /srv/scout

# The engine release to install. `stable` is the latest release; a branch or tag works too.
ARG SCOUT_REF=stable
# Its `sign-in` extra is for an accounts file with `sign_in`; nothing loads it otherwise.
RUN pip install --no-cache-dir \
    "scout-engine[sign-in] @ git+https://github.com/Raven-Scout/Scout@${SCOUT_REF}#subdirectory=plugin/engine"

COPY --chmod=0755 entrypoint.sh /usr/local/bin/scout-mcp-entrypoint
COPY --chmod=0755 accounts.sh /usr/local/bin/scout-mcp-accounts
USER scout
WORKDIR /home/scout
ENV PORT=8080
EXPOSE 8080
ENTRYPOINT ["/usr/local/bin/scout-mcp-entrypoint"]
