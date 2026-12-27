---
name: cloud-k8s-audit
description: Audit de sécurité Cloud, Docker, Terraform et Kubernetes (IAM moindre privilège, conteneurs root, secrets exposés, RBAC, NetworkPolicies, IaC).
---
# Skill : Audit Sécurité Cloud, Docker & Kubernetes

## 1. Cartographie IaC & Conteneurs
- Utilise `find_files` pour repérer `Dockerfile*`, `docker-compose*.yml`, `*.tf`, `*.yaml`/`*.yml` (manifests K8s / Helm / GitHub Actions).
- Exécute `scan_secrets(path=".")` pour repérer immédiatement toute clé cloud (`AKIA...`, tokens, clés privées) committée.

## 2. Contrôles Prioritaires (`grep_search` + `read_file`)
1. **Dockerfiles :** image `:latest` non épinglée, absence de `USER` non-root, copie de `.env`/secrets, `chmod 777`, privilèges `--privileged` ou montage `/var/run/docker.sock`.
2. **Kubernetes :** `runAsRoot` / absence de `securityContext` (`runAsNonRoot: true`, `readOnlyRootFilesystem: true`, `allowPrivilegeEscalation: false`), `ClusterRoleBinding` trop large (`cluster-admin`, `verbs: ["*"]`), absence de `NetworkPolicy`, secrets en clair dans ConfigMaps.
3. **Terraform / Cloud IAM :** politiques `"Action": "*"` / `"Resource": "*"`, buckets/stockages publics, groupes de sécurité `0.0.0.0/0` sur ports sensibles (22, 3389, 5432, 3306, 6379), absence de chiffrement KMS/TLS.
4. **CI/CD (GitHub Actions) :** injection via `${{ github.event.* }}` dans `run:`, actions tierces non épinglées par SHA, `permissions: write-all`.

## 3. Enregistrement & Rapport
- Consigne chaque écart confirmé via `manage_findings(action="add", ...)` avec le fichier/ligne exact et un correctif concret, puis propose d'exporter le rapport (`markdown` / `sarif`).
