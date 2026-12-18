# CPU embedding model

This package runs pinned `BAAI/bge-small-en-v1.5` on ARM64 CPUs using vLLM.
It exposes the cluster-local `bge-embeddings` InferenceService with the
served name `embedding`, as required by LibreChat's RAG API. It does not
create a public route or require a GPU.

```bash
enkictl model install embedding -p profiles/customer/profile.yaml
enkictl model status -p profiles/customer/profile.yaml
enkictl component install librechat -p profiles/customer/profile.yaml
```

The model shares the `huggingface-cache` PVC with the default text model.
Remove LibreChat before uninstalling its managed embedding model. Removing
the model preserves the shared cache.
