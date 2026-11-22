# Three images from one file:
#   docker build --target agent    -t adk-agent .   # every agent; AGENT_MODULE picks one
#   docker build --target helm-mcp -t helm-mcp .
#   docker build --target k8s-mcp  -t k8s-mcp .
# The agent image has no helm, no kubectl and no cluster credentials; only the
# tool servers do, and agents reach them through the einfachllm gateway.

FROM python:3.12-slim AS base
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
RUN useradd --uid 10001 --create-home app
ARG TARGETARCH=amd64

FROM base AS agent
COPY einfachllm_agent ./einfachllm_agent
COPY agents ./agents
USER 10001
EXPOSE 8080
CMD ["uvicorn", "einfachllm_agent.serve:app", "--host", "0.0.0.0", "--port", "8080"]

FROM base AS tools
COPY tools/__init__.py tools/common.py ./tools/

FROM tools AS helm-mcp
ARG HELM_VERSION=v3.16.4
ADD https://get.helm.sh/helm-${HELM_VERSION}-linux-${TARGETARCH}.tar.gz /tmp/helm.tgz
RUN tar -xzf /tmp/helm.tgz -C /usr/local/bin --strip-components=1 linux-${TARGETARCH}/helm \
    && rm /tmp/helm.tgz && helm version --short
COPY tools/helm_mcp ./tools/helm_mcp
USER 10001
ENV HELM_CACHE_HOME=/tmp/helm/cache HELM_CONFIG_HOME=/tmp/helm/config HELM_DATA_HOME=/tmp/helm/data
EXPOSE 9000
CMD ["python", "-m", "tools.helm_mcp.server"]

FROM tools AS k8s-mcp
ARG KUBECTL_VERSION=v1.31.0
ADD https://dl.k8s.io/release/${KUBECTL_VERSION}/bin/linux/${TARGETARCH}/kubectl /usr/local/bin/kubectl
RUN chmod 0755 /usr/local/bin/kubectl && kubectl version --client
COPY tools/k8s_mcp ./tools/k8s_mcp
USER 10001
EXPOSE 9001
CMD ["python", "-m", "tools.k8s_mcp.server"]
