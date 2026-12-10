# Embeddings

## Model routing

The HTTPRoute preserves vLLM's Cohere Embed API at `/v2/embed`. Omit `x-embedding-model` to use `bge-small-en-v1.5` (the default), or set it to `qwen3-embedding-0.6b` or `bge-m3` to select those models.

OpenSearch Neural Sparse Encoding v1 returns sparse vectors through vLLM's native `/pooling` API. Send those requests to `/pooling` with `x-embedding-model: neural-sparse-v1`; this uses the vLLM pooling API rather than Cohere `/v2/embed`. The checkpoint is ungated and licensed Apache-2.0.

## Cohere hosted embeddings

The optional `external-cohere` package routes `/v2/embed` requests with
`x-embedding-model` set to `embed-v5.0-pro`, `embed-v5.0-fast`, or `embed-v5.0`
to the real Cohere API. It is installed separately, so local-only deployments
do not need a Cohere key:

```bash
cp models/embedding/external-cohere/.env.example models/embedding/external-cohere/.env
chmod 600 models/embedding/external-cohere/.env
# Set credential to "Bearer <your-cohere-api-key>", without quotes.
kubectl apply -k models/embedding/external-cohere
```

The ignored `.env` generates the `external-cohere-credential` Secret. Its
`credential` value must include the `Bearer ` prefix. Never commit the key.
Install the shared [machine-access policy](../../docs/authentication.md#machine-access-gateway-api-keys)
with `kubectl apply -k models`; callers still authenticate with their separate
Gateway API key. The gateway replaces that credential with the Cohere key only
for this route.

For example:

```bash
curl https://ai.zer0.garden/v2/embed \
  -H "Authorization: Bearer $GATEWAY_API_KEY" \
  -H "Content-Type: application/json" \
  -H "x-embedding-model: embed-v5.0-pro" \
  -d '{"model":"embed-v5.0-pro","input_type":"search_document","texts":["hello"],"embedding_types":["float"]}'
```

Set the request body's `model` separately; the route does not check or modify
it. Use a model available to your Cohere account and the
[native Embed API](https://docs.cohere.com/reference/embed) request format.
Cohere charges and rate limits apply. If the optional route is not installed,
the existing `/v2/embed` default can instead select the local model; verify the
route is installed before sending Cohere requests.
