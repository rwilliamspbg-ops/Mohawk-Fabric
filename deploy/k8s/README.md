# Kubernetes multi-node demo manifests (plain, no Helm required)
#
# Apply order:
#   kubectl apply -f deploy/k8s/
#
# Prerequisite: the images must exist in the cluster's container registry or be
# loaded with `kind load docker-image` / `minikube cache add`. The manifests
# use the tags below; override per cluster:
#
#   kubectl -n mohawk-fabric set image deployment/mohawk-control-plane \
#     control-plane=<registry>/mohawk-fabric-control-plane:1.0.0
#   kubectl -n mohawk-fabric set image deployment/mohawk-workers \
#     worker=<registry>/mohawk-fabric-mock-worker:1.0.0
#   kubectl -n mohawk-fabric set image deployment/mohawk-gateway \
#     gateway=<registry>/mohawk-fabric-control-plane:1.0.0
#
# The core image contains both mohawk-control-plane and mohawk-gateway; the
# Gateway Deployment selects it with MF_SERVICE=gateway (optional set).
#
# What this demo proves:
#   * control plane deploys as a hardened non-root workload with probes
#   * three worker replicas spread across nodes when the cluster has >=3 nodes
#     (ScheduleAnyway, so single-node clusters still schedule)
#   * a ClusterIP service fronts the worker replicas
#
# What it does NOT prove:
#   * real tensor-split placement or routing: those are exercised by
#     `make two-node` / `make failover` on localhost with RPC workers, not by
#     this stub workload.
# Optional Gateway (:8000), applied after the default set:
#   kubectl apply -f deploy/k8s/optional/
#
#   60-deployment-gateway.yaml  Gateway from the core image (MF_SERVICE=gateway),
#                              keys from the mohawk-gateway-secrets Secret
#   65-secret.yaml              placeholder API/admin keys (replace before use;
#                              keys must be >= 16 characters)
#   70-register-worker.yaml     one-shot Job registering the mock worker and
#                              model into the Gateway
#
# The default set excludes the Gateway; mTLS and real llama.cpp worker
# registration remain external concerns documented in
# docs/PHASE5_INSTALL.md and docs/PACKAGING_DEPENDENCIES.md.
#
# The mock worker is a deterministic OpenAI-shaped stub, not an inference
# engine, and carries no model weights.