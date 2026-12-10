from enkictl.components.internal import Crawl4aiComponent, SearxngComponent
from enkictl.components.librechat import LibreChatComponent

REGISTRY = {
    "searxng": SearxngComponent,
    "crawl4ai": Crawl4aiComponent,
    "librechat": LibreChatComponent,
}
