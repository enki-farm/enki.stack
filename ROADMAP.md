# Roadmap

This document tracks planned work for enki.stack. Priorities reflect the order
currently listed in the project; items without a priority remain unranked.

## Priority 1

- Harden production artifact storage.
- Improve platform hardening and documentation.

## Priority 2

- Add a vLLM semantic router.
- Add a self-hosted code interpreter for LibreChat.

## Unprioritized

- Add Zot backups, retention, and large-model ingress.
- Configure platform-wide Envoy AI Gateway rate limiting and validate direct
  predictor bypass prevention. Machine-to-machine API-key authentication is
  implemented; see [machine access](docs/authentication.md#machine-access-gateway-api-keys).
- Add tolerations to the NVIDIA GPU plugin so it does not run on CPU-only nodes
  in the AKS deployment path. DGX Spark uses the GPU Operator instead.
