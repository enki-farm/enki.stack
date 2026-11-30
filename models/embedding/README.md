# Embeddings

## Model routing

The HTTPRoute preserves vLLM's Cohere Embed API at `/v2/embed`. Omit `x-embedding-model` to use `bge-small-en-v1.5` (the default), or set it to `qwen3-embedding-0.6b` or `bge-m3` to select those models.

OpenSearch Neural Sparse Encoding v1 returns sparse vectors through vLLM's native `/pooling` API. Send those requests to `/pooling` with `x-embedding-model: neural-sparse-v1`; this uses the vLLM pooling API rather than Cohere `/v2/embed`. The checkpoint is ungated and licensed Apache-2.0.
