#!/usr/bin/env bash
# Tear down the k8s stack. By default just deletes the `audiobook`
# namespace (fast, keeps the cluster itself around for the next
# `minikube-up.sh`). Pass --delete-cluster to also `minikube delete` the
# whole VM/container (frees ~all the disk minikube is using).
#
# Usage:
#   scripts/minikube-down.sh
#   scripts/minikube-down.sh --delete-cluster
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"
export PATH="$HOME/.local/bin:$PATH"

DELETE_CLUSTER=0
for arg in "$@"; do
    case "$arg" in
        --delete-cluster) DELETE_CLUSTER=1 ;;
        -h|--help)
            sed -n '2,9p' "$0"
            exit 0
            ;;
        *)
            echo "unknown argument: $arg" >&2
            exit 1
            ;;
    esac
done

if ! command -v kubectl >/dev/null; then
    echo "kubectl not found on PATH -- nothing to tear down"
    exit 0
fi

if kubectl get namespace audiobook >/dev/null 2>&1; then
    echo "==> deleting namespace audiobook (all Deployments/Services/Jobs in it)"
    kubectl delete namespace audiobook --wait=true --timeout=120s
else
    echo "==> namespace audiobook not present, nothing to delete"
fi

if [ "$DELETE_CLUSTER" -eq 1 ]; then
    echo "==> minikube delete"
    minikube delete
else
    echo "==> cluster left running (minikube status below). Use --delete-cluster to remove it entirely."
    minikube status || true
fi
