# node:24-bookworm-slim
FROM docker.io/library/node@sha256:dc26ae92c9fb15cf6b1d63e20f0944b2efe0f115b20e00be48fb23fceb061c54 AS claude
RUN npm install -g --no-audit --no-fund @anthropic-ai/claude-code@2.1.325
# axe-core supplies the contrast check of the fixed website audit (MPL-2.0, shipped unmodified).
RUN npm install --prefix /opt/axe --no-audit --no-fund axe-core@4.14.1

# python:3.14.9-slim-trixie
FROM docker.io/library/python@sha256:35caba83af2fe6da9a5d922f9b0156f21d1246a48278c58a08bd253303ba42e8
# Claude Code ships as one self-contained binary.
COPY --from=claude /usr/local/lib/node_modules/@anthropic-ai/claude-code/bin/claude.exe /usr/local/bin/claude
COPY --from=claude /usr/local/bin/node /usr/local/bin/node
# npm installs declared npm dependencies during the executor's registry-only install step.
COPY --from=claude /usr/local/lib/node_modules/npm /usr/local/lib/node_modules/npm
RUN ln -s ../lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm
# Headless Chromium and Python Playwright let the judge exercise and screenshot websites in the application
# sandbox. Playwright launches Chromium without its own sandbox; the networkless container is the boundary.
# pytest runs a project's own Python tests for code-quality-v1.
ENV PLAYWRIGHT_BROWSERS_PATH=/ms-playwright
RUN apt-get update \
    && apt-get install -y --no-install-recommends libatomic1 \
    && pip install --no-cache-dir --root-user-action=ignore playwright==1.65.3 pytest==9.1.1 \
    && python -m playwright install --with-deps --only-shell chromium \
    && rm -rf /var/lib/apt/lists/*
COPY --from=claude /opt/axe/node_modules/axe-core/axe.min.js /usr/local/share/factory-horde/axe.min.js
COPY skills /usr/local/bin/skills
COPY visual /usr/local/bin/visual
COPY wayfinding /usr/local/bin/wayfinding
COPY code-quality /usr/local/bin/code-quality
COPY security /usr/local/bin/security
# The fixed website audits of visual-v1 and wayfinding-v1 and the probe of security-v1 run in the application
# sandbox, which is this image.
COPY --chmod=0555 site_audit.py /usr/local/bin/site-audit
COPY --chmod=0555 wayfinding_audit.py /usr/local/bin/wayfinding-audit
COPY --chmod=0555 security_probe.py /usr/local/bin/security-probe
COPY --chmod=0555 judge.py /usr/local/bin/factory-horde-judge
# The root filesystem is read-only at run time; /tmp is the only writable scratch space.
ENV HOME=/tmp/home \
    PYTHONUNBUFFERED=1 \
    DISABLE_AUTOUPDATER=1 \
    CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1
USER 1000:1000
LABEL org.opencontainers.image.source="https://github.com/backend-developers-ltd/factory-horde"
LABEL org.opencontainers.image.description="FactoryHorde adaptive project judge with isolated execution and frozen criteria"
ENTRYPOINT ["/usr/local/bin/factory-horde-judge"]
