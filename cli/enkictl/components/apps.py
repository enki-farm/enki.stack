from enkictl.components.internal import Crawl4aiComponent, SearxngComponent
from enkictl.components.librechat import LibreChatComponent
from enkictl.components.models import (
    ModelAccessComponent,
    ModelCacheComponent,
    ModelDefaultComponent,
    ModelEmbeddingComponent,
)

REGISTRY = {
    "searxng": SearxngComponent,
    "crawl4ai": Crawl4aiComponent,
    "librechat": LibreChatComponent,
    "model-cache": ModelCacheComponent,
    "model-access": ModelAccessComponent,
    "model-default": ModelDefaultComponent,
    "model-embedding": ModelEmbeddingComponent,
}
