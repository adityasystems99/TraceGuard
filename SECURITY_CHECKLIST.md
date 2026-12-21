# TraceGuard Security Checklist

## Identity and access

- [x] OIDC is required in staging/production.
- [x] Issuer must use HTTPS in production.
- [x] CORS must be explicit HTTPS origins in production.
- [x] Production action RBAC is disabled by default.
- [ ] Map real IdP roles and test viewer/operator/admin authorization with real tokens.
- [ ] Verify the agent service account cannot patch deployments while actions are disabled.
- [ ] Review namespace and action namespace scope with the platform owner.

## Secrets and encryption

- [x] Kafka supports SASL/TLS and secrets are mounted as files.
- [x] PostgreSQL is required in production and is configured through a Secret file.
- [x] TLS ingress is required in production.
- [x] Secret provisioning helper avoids putting credential values in Git or command args.
- [ ] Verify Kafka CA trust and PostgreSQL certificate validation in staging.
- [ ] Rotate Kafka, database, OIDC, registry, and optional LLM credentials and document owners.
- [ ] Confirm Kubernetes encryption at rest and external secret backup policy.

## Workload hardening

- [x] Containers run non-root with dropped capabilities and read-only root filesystems.
- [x] Images and dependencies are pinned or hash-locked in the build path.
- [x] NetworkPolicies deny ingress by default and restrict component ingress.
- [x] Production rejects local values and `imagePullPolicy: Never`.
- [ ] Enforce signed images/attestations at admission.
- [ ] Run a cluster policy scanner (for example, restricted Pod Security and NetworkPolicy checks).
- [ ] Confirm egress restrictions for Kafka, PostgreSQL, OIDC, Kubernetes API, and monitoring.

## Supply chain and CI

- [x] CI runs secret scanning and Trivy high/critical vulnerability scans.
- [x] Backend runtime dependencies use a hash-pinned lock file.
- [ ] Define the vulnerability exception process and expiry owner.
- [ ] Publish SBOMs and retain scan/attestation artifacts per release.
- [ ] Pin every third-party GitHub Action by immutable commit or approved policy.

## Acceptance criteria

Security is release-ready only when all unchecked staging items have fresh evidence,
critical/high findings are resolved or formally accepted, and the service owner signs the
RBAC, secret rotation, ingress, and image provenance review.
