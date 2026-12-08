#!/usr/bin/env fish
# Manage the JungleTicker GKE cluster lifecycle (pause, resume/restore, delete, create, status).
#
# Usage:
#   ./scripts/gke-cluster.fish pause              # Scale cpu-pool to 0 nodes (keeps cluster & PVC)
#   ./scripts/gke-cluster.fish resume [nodes]     # Scale cpu-pool to N nodes (default 2) & wait
#   ./scripts/gke-cluster.fish restore [nodes]    # Alias for resume
#   ./scripts/gke-cluster.fish delete             # Delete entire GKE cluster ($0 compute & LB)
#   ./scripts/gke-cluster.fish create [nodes]     # Recreate GKE cluster & apply k8s/overlays/gke
#   ./scripts/gke-cluster.fish status             # Show cluster, nodes, pods, and sound-player IP

set -l script_dir (dirname (status filename))
if test -f "$script_dir/gke_env.fish"
    source "$script_dir/gke_env.fish" >/dev/null
else if test -z "$GKE_CLUSTER"; or test -z "$ZONE"; or test -z "$PROJECT_ID"
    echo "Error: scripts/gke_env.fish not found and PROJECT_ID/GKE_CLUSTER/ZONE not set." >&2
    exit 1
end

if test (count $argv) -lt 1
    echo "Usage: ./scripts/gke-cluster.fish <pause | resume [N] | restore [N] | delete | create [N] | status>" >&2
    exit 1
end

set -l cmd $argv[1]
set -l node_count 2
if test (count $argv) -ge 2
    set node_count $argv[2]
end

switch $cmd
    case pause
        echo "Scaling $GKE_CLUSTER ($ZONE) cpu-pool to 0 nodes..."
        gcloud container clusters resize $GKE_CLUSTER \
            --node-pool=cpu-pool \
            --num-nodes=0 \
            --zone=$ZONE \
            --quiet

    case resume restore
        echo "Scaling $GKE_CLUSTER ($ZONE) cpu-pool to $node_count nodes..."
        gcloud container clusters resize $GKE_CLUSTER \
            --node-pool=cpu-pool \
            --num-nodes=$node_count \
            --zone=$ZONE \
            --quiet
        gcloud container clusters get-credentials $GKE_CLUSTER --zone=$ZONE
        for svc in postgres time-service market-sentiment news-ingester market-indices market-signal sound-player health-monitor stock-anomalies
            kubectl rollout status deployment/$svc
        end
        kubectl get ingress jungleticker-ingress

    case delete
        echo "Deleting GKE cluster $GKE_CLUSTER ($ZONE)..."
        gcloud container clusters delete $GKE_CLUSTER --zone=$ZONE

    case create
        echo "Creating GKE cluster $GKE_CLUSTER ($ZONE) with $node_count x e2-medium..."
        gcloud container clusters create $GKE_CLUSTER \
            --zone=$ZONE \
            --num-nodes=$node_count \
            --machine-type=e2-medium
        gcloud container clusters get-credentials $GKE_CLUSTER --zone=$ZONE
        set -l repo_root (dirname $script_dir)
        if test -n "$JUNGLETICKER_DOMAIN"
            kubectl kustomize "$repo_root/k8s/overlays/gke" | sed "s/DOMAIN/$JUNGLETICKER_DOMAIN/g" | kubectl apply -f -
        else
            kubectl apply -k "$repo_root/k8s/overlays/gke"
        end
        for svc in postgres time-service market-sentiment news-ingester market-indices market-signal sound-player health-monitor stock-anomalies
            kubectl rollout status deployment/$svc
        end
        kubectl get ingress jungleticker-ingress

    case status
        gcloud container clusters list --filter="name=$GKE_CLUSTER"
        gcloud container clusters get-credentials $GKE_CLUSTER --zone=$ZONE >/dev/null 2>&1
        if test $status -eq 0
            kubectl get nodes,pods,svc
        end

    case '*'
        echo "Unknown command: $cmd (expected pause, resume, restore, delete, create, or status)" >&2
        exit 1
end
