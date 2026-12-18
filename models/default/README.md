# Default text model

The supported `fast` alias serves
[LiquidAI/LFM2.5-1.2B-Instruct](https://huggingface.co/LiquidAI/LFM2.5-1.2B-Instruct)
through vLLM and KServe. The model weights are downloaded from Hugging Face;
they are not distributed with this repository. Review the model's LFM Open
License before use or redistribution. It is a small, text-only model and is
not recommended by its provider for knowledge-intensive tasks or programming.

The image, model, tokenizer and remote-code revisions are pinned. The
configuration uses `--trust-remote-code`, requires a Ready GPU node advertising
`nvidia.com/gpu.shared`, and sets vLLM GPU memory utilization to 0.8. GPU
time-slicing does not isolate memory. The pins and workload still require
end-to-end validation on the target DGX Spark.

Configure gateway keys as described in the [CLI guide](../../docs/cli.md#models),
then install or reconcile. The CLI sets the route hostname from the profile and
attaches it to the gateway; the route manifest alone is not a deployable route.

```bash
enkictl model install default -p profiles/customer/profile.yaml --dry-run
enkictl model install default -p profiles/customer/profile.yaml
enkictl model status -p profiles/customer/profile.yaml
```

Send OpenAI-compatible requests to `https://ai.<domain>/v1/chat/completions`
with `Authorization: Bearer <gateway-api-key>`, `x-ai-eg-model: fast` and
`"model": "fast"` in the request body. Verify valid and invalid credentials
against the actual gateway before relying on access controls.

Remove the model with `enkictl model uninstall default -p <profile>`. Its
shared cache and gateway access policy remain installed.
