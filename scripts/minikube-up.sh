#!/usr/bin/env bash
# Bring up the whole audiobook-generator stack on a local minikube
# cluster: install minikube/kubectl (as user binaries, no sudo) if
# missing, start the cluster with ROCm device access, load the
# already-built images in, and apply the k8s manifests.
#
# Idempotent -- safe to re-run. Usage:
#   scripts/minikube-up.sh                  # core stack (api + kokoro/chatterbox/qwen3tts)
#   scripts/minikube-up.sh --with-tada      # also deploys engine-tada (experimental)
#   scripts/minikube-up.sh --download-models  # also runs the model-prefetch Jobs
#   scripts/minikube-up.sh --skip-images    # skip `minikube image load` (fast re-apply
#                                            # after only editing manifests, not images)
#
# See README.md's "Running on Kubernetes (minikube)" section for the full
# picture (why hostPath not PV/PVC, why `privileged: true` not a device
# plugin, how to iterate, teardown, etc).
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

# ---- pinned tool versions (checksummed on install) -------------------
KUBECTL_VERSION="v1.37.0"
MINIKUBE_VERSION="v1.39.0"
BIN_DIR="$HOME/.local/bin"

WITH_TADA=0
DOWNLOAD_MODELS=0
SKIP_IMAGES=0
for arg in "$@"; do
    case "$arg" in
        --with-tada) WITH_TADA=1 ;;
        --download-models) DOWNLOAD_MODELS=1 ;;
        --skip-images) SKIP_IMAGES=1 ;;
        -h|--help)
            sed -n '2,17p' "$0"
            exit 0
            ;;
        *)
            echo "unknown argument: $arg" >&2
            exit 1
            ;;
    esac
done

# ---- 1. install minikube/kubectl into ~/.local/bin if missing --------
mkdir -p "$BIN_DIR"

install_kubectl() {
    local current=""
    if [ -x "$BIN_DIR/kubectl" ]; then
        current="$("$BIN_DIR/kubectl" version --client -o json 2>/dev/null \
            | python3 -c 'import json,sys; print(json.load(sys.stdin)["clientVersion"]["gitVersion"])' 2>/dev/null || true)"
    fi
    if [ "$current" = "$KUBECTL_VERSION" ]; then
        echo "==> kubectl $KUBECTL_VERSION already installed"
        return
    fi
    echo "==> installing kubectl $KUBECTL_VERSION into $BIN_DIR"
    local tmp; tmp="$(mktemp -d)"
    curl -sLo "$tmp/kubectl" "https://dl.k8s.io/release/${KUBECTL_VERSION}/bin/linux/amd64/kubectl"
    curl -sL "https://dl.k8s.io/release/${KUBECTL_VERSION}/bin/linux/amd64/kubectl.sha256" -o "$tmp/kubectl.sha256"
    (cd "$tmp" && echo "$(cat kubectl.sha256)  kubectl" | sha256sum -c -)
    install -m 0755 "$tmp/kubectl" "$BIN_DIR/kubectl"
    rm -rf "$tmp"
}

install_minikube() {
    local current=""
    if [ -x "$BIN_DIR/minikube" ]; then
        current="$("$BIN_DIR/minikube" version --short 2>/dev/null | tr -d '\r' || true)"
        [ -z "$current" ] && current="$("$BIN_DIR/minikube" version 2>/dev/null | awk '/version:/{print $3}')"
    fi
    if [ "$current" = "$MINIKUBE_VERSION" ]; then
        echo "==> minikube $MINIKUBE_VERSION already installed"
        return
    fi
    echo "==> installing minikube $MINIKUBE_VERSION into $BIN_DIR"
    local tmp; tmp="$(mktemp -d)"
    curl -sLo "$tmp/minikube" "https://github.com/kubernetes/minikube/releases/download/${MINIKUBE_VERSION}/minikube-linux-amd64"
    curl -sL "https://github.com/kubernetes/minikube/releases/download/${MINIKUBE_VERSION}/minikube-linux-amd64.sha256" -o "$tmp/minikube.sha256"
    (cd "$tmp" && echo "$(cat minikube.sha256)  minikube" | sha256sum -c -)
    install -m 0755 "$tmp/minikube" "$BIN_DIR/minikube"
    rm -rf "$tmp"
}

install_kubectl
install_minikube

export PATH="$BIN_DIR:$PATH"
if ! command -v minikube >/dev/null || ! command -v kubectl >/dev/null; then
    echo "FATAL: $BIN_DIR is not on PATH in this shell -- add it and re-run" >&2
    exit 1
fi

# ---- 2. start the cluster ---------------------------------------------
if minikube status -p minikube >/dev/null 2>&1 && [ "$(minikube status -p minikube -o json 2>/dev/null | python3 -c 'import json,sys; print(json.load(sys.stdin).get("Host",""))' 2>/dev/null)" = "Running" ]; then
    echo "==> minikube already running"
else
    echo "==> starting minikube (docker driver, ROCm devices via node privilege)"
    minikube start \
        --driver=docker \
        --container-runtime=docker \
        --cpus=12 \
        --memory=24g \
        --disk-size=120g \
        --mount \
        --mount-string="${REPO_ROOT}:/repo"
fi

echo "==> confirming /dev/kfd + /dev/dri are visible inside the minikube node"
if ! minikube ssh -- ls -l /dev/kfd /dev/dri >/tmp/minikube-gpu-check.$$ 2>&1; then
    cat /tmp/minikube-gpu-check.$$ >&2
    rm -f /tmp/minikube-gpu-check.$$
    echo "FATAL: /dev/kfd or /dev/dri not visible inside the minikube node." >&2
    echo "The docker-driver node container must see the host's ROCm devices" >&2
    echo "for engine Pods (privileged: true) to use the GPU -- see README's" >&2
    echo "k8s section. Nothing was deployed." >&2
    exit 1
fi
cat /tmp/minikube-gpu-check.$$
rm -f /tmp/minikube-gpu-check.$$

echo "==> confirming /repo mount is live (data/models/samples)"
if ! minikube ssh -- ls /repo/data /repo/models /repo/samples >/dev/null 2>&1; then
    echo "FATAL: /repo is not mounted inside the minikube node (expected from" >&2
    echo "--mount --mount-string=${REPO_ROOT}:/repo at start time). Try:" >&2
    echo "  minikube mount ${REPO_ROOT}:/repo &" >&2
    exit 1
fi

# ---- 2b. work around broken external DNS in the cluster ----------------
# Observed on this host: the minikube node's own /etc/resolv.conf points
# at the docker-embedded resolver for the "minikube" network
# (192.168.49.1), which SERVFAILs on every external lookup here (the host
# itself resolves fine -- this is specific to that per-network embedded
# resolver, not a real connectivity problem: querying a public resolver
# directly, e.g. `nslookup <host> 8.8.8.8`, works from the same node).
# CoreDNS's default Corefile forwards non-cluster queries to that same
# broken `/etc/resolv.conf`, so every engine Pod inherits it -- e.g.
# Kokoro's `/load` fails entirely, not just slowly, because `misaki`
# hard-fails on a `raw.githubusercontent.com` lookup it makes at load
# time. Detected (not assumed) each run, and only patched if actually
# broken, so this is a no-op on a host where it isn't an issue.
echo "==> checking external DNS resolution inside the cluster"
if minikube ssh -- getent hosts raw.githubusercontent.com >/dev/null 2>&1; then
    echo "==> external DNS OK, no CoreDNS patch needed"
else
    echo "==> external DNS is broken via the node's default resolver -- patching CoreDNS to forward to 1.1.1.1/8.8.8.8 instead"
    kubectl apply -f - <<'YAML'
apiVersion: v1
kind: ConfigMap
metadata:
  name: coredns
  namespace: kube-system
data:
  Corefile: |
    .:53 {
        log
        errors
        health {
           lameduck 5s
        }
        ready
        kubernetes cluster.local in-addr.arpa ip6.arpa {
           pods insecure
           fallthrough in-addr.arpa ip6.arpa
           ttl 30
        }
        prometheus :9153
        hosts {
           192.168.49.1 host.minikube.internal
           fallthrough
        }
        forward . 1.1.1.1 1.0.0.1 8.8.8.8 {
           max_concurrent 1000
        }
        cache 30 {
           disable success cluster.local
           disable denial cluster.local
        }
        loop
        reload
        loadbalance
    }
YAML
    kubectl -n kube-system rollout restart deployment coredns
    kubectl -n kube-system rollout status deployment coredns --timeout=120s
fi

# ---- 3. load images --------------------------------------------------
if [ "$SKIP_IMAGES" -eq 1 ]; then
    echo "==> --skip-images: not loading images (assuming already loaded)"
else
    IMAGES=(audiobook-api audiobook-engine-kokoro audiobook-engine-chatterbox audiobook-engine-qwen3tts)
    if [ "$WITH_TADA" -eq 1 ]; then
        IMAGES+=(audiobook-engine-tada)
    fi
    LOADED="$(minikube image ls 2>/dev/null || true)"
    for img in "${IMAGES[@]}"; do
        if ! docker image inspect "${img}:latest" >/dev/null 2>&1; then
            echo "==> WARNING: ${img}:latest not found on host -- build it first (just build-base && docker compose build ...). Skipping."
            continue
        fi
        if echo "$LOADED" | grep -q "docker.io/library/${img}:latest\|${img}:latest"; then
            echo "==> ${img}:latest already loaded into minikube"
            continue
        fi
        echo "==> loading ${img}:latest into minikube (this can take a while -- ~20GB images)"
        time minikube image load "${img}:latest"
    done
fi

# ---- 4. apply manifests -----------------------------------------------
OVERLAY="k8s/overlays/minikube"
if [ "$WITH_TADA" -eq 1 ]; then
    OVERLAY="k8s/overlays/minikube-tada"
fi
echo "==> applying $OVERLAY"
kubectl apply -k "$OVERLAY"

echo "==> waiting for rollout (this can take several minutes on a cold cluster --"
echo "    engine containers import torch/ROCm on startup even before any model load)"
kubectl -n audiobook rollout status deployment/api --timeout=600s
kubectl -n audiobook rollout status deployment/engine-kokoro --timeout=600s
kubectl -n audiobook rollout status deployment/engine-chatterbox --timeout=600s
kubectl -n audiobook rollout status deployment/engine-qwen3tts --timeout=600s
if [ "$WITH_TADA" -eq 1 ]; then
    kubectl -n audiobook rollout status deployment/engine-tada --timeout=600s
fi

# ---- 5. optional model download ---------------------------------------
if [ "$DOWNLOAD_MODELS" -eq 1 ]; then
    echo "==> running model-download Jobs (deleting any prior run first -- Jobs are immutable)"
    kubectl -n audiobook delete job download-models-kokoro download-models-chatterbox download-models-qwen3tts --ignore-not-found
    kubectl apply -f k8s/base/jobs/download-models.yaml -n audiobook
    kubectl -n audiobook wait --for=condition=complete --timeout=1800s \
        job/download-models-kokoro job/download-models-chatterbox job/download-models-qwen3tts
    if [ "$WITH_TADA" -eq 1 ]; then
        kubectl -n audiobook delete job download-models-tada --ignore-not-found
        kubectl apply -f k8s/base/jobs/download-models-tada.yaml -n audiobook
        kubectl -n audiobook wait --for=condition=complete --timeout=1800s job/download-models-tada || \
            echo "==> WARNING: engine-tada prefetch failed -- continuing (see PROGRESS.md M6)"
    fi
fi

echo "==> pods:"
kubectl get pods -n audiobook -o wide

echo
echo "==> done. Reach the UI at:"
echo "    kubectl port-forward -n audiobook svc/api 8000:8000   (then http://localhost:8000)"
echo "  or:"
echo "    \$(minikube ip):30080   (fixed NodePort)"
echo
echo "Run scripts/k8s-smoke.sh to verify the stack end to end."
