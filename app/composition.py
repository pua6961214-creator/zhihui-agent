"""组合根。生产适配器与测试替身通过这里的构造函数组装。"""

from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from functools import partial
from threading import BoundedSemaphore

from app.application.agents.agent import DesignAgent
from app.application.context.recall import HistoryIndex
from app.application.memory import DesignMemory
from app.application.retrieval.design_rag import knowledge
from app.application.retrieval.library import VisualLibrary
from app.application.retrieval.research import ReferenceSearch
from app.application.usecases.catalog_import import CatalogImporter
from app.application.usecases.conversation import Chat
from app.application.usecases.discovery import DiscoverProducts
from app.application.usecases.ingestion import MarketIngestion
from app.application.usecases.works import Works
from app.application.workflows.turn import ProductTurn
from app.application.workflows.workflow import GenerateSet
from app.domain.design.models import Brief
from app.infrastructure.commerce.category_search import CategorySearch
from app.infrastructure.commerce.discovery_store import DiscoveryStore
from app.infrastructure.commerce.market_queue import MarketQueue
from app.infrastructure.commerce.marketplaces import Marketplaces
from app.infrastructure.commerce.shops import Storefronts
from app.infrastructure.config import ASSETS, ROOT, Settings
from app.infrastructure.embedding.design_embedding import DesignEncoder
from app.infrastructure.embedding.visual_encoder import VisualEncoder
from app.infrastructure.llm.model_registry import ModelRegistry
from app.infrastructure.llm.provider import ModelProvider
from app.infrastructure.persistence.design_memory import SharedDesignMemory, SQLiteDesignMemory
from app.infrastructure.persistence.drafts import DraftStore
from app.infrastructure.persistence.storage import Conversations, store_for
from app.infrastructure.queue.dispatcher import Dispatcher
from app.infrastructure.rendering.aesthetic import AestheticJudge
from app.infrastructure.rendering.compositor import PillowCompositor, style_preview
from app.infrastructure.vector.candidate_match import CandidateMatcher
from app.infrastructure.vector.semantic_index import SemanticIndex
from app.infrastructure.vector.vector_index import SQLiteVectorIndex
from app.infrastructure.vision.food_check import FoodCheck
from app.infrastructure.vision.local import LocalVision, decode
from app.infrastructure.vision.reference_vision import inspect_gallery, read_package
from app.infrastructure.vision.sam2 import Sam2

DEMO = Brief(name="鼠尾草绿头戴式耳机", selling_points="柔和配色，弧形头梁")


class Studio:
    sample_image = ASSETS / "headphones.png"
    style_preview = staticmethod(style_preview)
    decode_upload = staticmethod(decode)

    def __init__(
        self,
        settings: Settings,
        *,
        vision=None,
        provider=None,
        research=None,
        library=None,
        market_transport=None,
        discovery_factory=CategorySearch,
    ):
        self.registry = ModelRegistry(settings)
        self.store = store_for(settings)
        self.history_index = HistoryIndex(DesignEncoder if settings.semantic_search else None)
        self.memory = DesignMemory(
            SharedDesignMemory(self.store)
            if self.store.shared
            else SQLiteDesignMemory(settings.data),
            self.store,
        )
        self.provider = provider or ModelProvider(settings)
        self.chat = Chat(self, Conversations(self.store))
        self.drafts = DraftStore(self.store, settings.draft_days)
        self.tasks = None
        if settings.queue.backend == "redis":
            self.tasks = Dispatcher(self, settings)
        else:
            self.chat_pool = ThreadPoolExecutor(max_workers=3, thread_name_prefix="chat")
            self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="render")
            self.slots = BoundedSemaphore(3)
        self.research = research
        self.library = None
        if settings.vector_search:
            self.library = library or VisualLibrary(
                SemanticIndex(
                    settings.data,
                    ROOT / "runtime/models/clip-b32",
                    multichannel=settings.multichannel,
                )
                if settings.semantic_search
                else SQLiteVectorIndex(settings.data),
                VisualEncoder(ROOT / "runtime/vision"),
            )
        self.food_check = FoodCheck(
            ROOT / "runtime/models/clip-b32", self.library.index if self.library else None
        )
        self.segmenter = Sam2(ROOT / "runtime/models/sam2.1-tiny")
        self.market_transport = market_transport
        self.discovery_factory = discovery_factory
        self.vision = vision or LocalVision(ROOT / "runtime/vision", segmenter=self.segmenter)
        # 采集的参考图只做轻量分离，避免批量导入逐张调用 SAM。
        self._catalog_vision = vision or LocalVision(ROOT / "runtime/vision")
        self.workflow = GenerateSet(
            self._design_agent(settings),
            self.vision,
            PillowCompositor(AestheticJudge(self.food_check) if settings.aesthetic_model else None),
            self.store,
            self.research_for(settings),
        )

        self.works = Works(self.store, self.workflow)

    def discovery_for(self, settings, image, subject, context):
        importer = None
        store = None
        if self.library and settings.market_ingest:
            importer = CatalogImporter(
                MarketQueue(self.library.index), self.library, self._catalog_vision
            )
            if settings.mysql_ingest:
                store = DiscoveryStore(self.library.index)
        matcher = CandidateMatcher(
            self.library.index if self.library else None,
            image,
            subject,
            context,
            getattr(self.vision, "binary", None),
        )
        return DiscoverProducts(
            self.discovery_factory(settings.data), importer, settings.market_ingest, matcher, store
        )

    def research_for(self, settings):
        if self.research:
            return self.research
        markets = (
            Marketplaces(settings.markets, self.market_transport)
            if settings.shopping and settings.markets.enabled_platforms()
            else None
        )
        allowed = set(settings.market_ingest).intersection(settings.markets.enabled_platforms())
        ingestion = None
        if markets and allowed and self.library:
            ingestion = MarketIngestion(
                MarketQueue(self.library.index), self.library, self._catalog_vision, allowed
            )
        return ReferenceSearch(
            Storefronts(), partial(inspect_gallery, ROOT / "runtime/vision"), markets, ingestion
        )

    def provider_for(self, settings):
        if settings == self.registry.defaults:
            return self.provider
        return ModelProvider(settings, transport=getattr(self.provider, "transport", None))

    def _design_agent(self, settings):
        return DesignAgent(
            self.provider_for(settings),
            settings.with_vision,
            partial(read_package, ROOT / "runtime/vision"),
            self.food_check,
            self.segmenter,
            appearance_encoder=lambda: (
                getattr(getattr(self.library, "index", None), "model", None)
                or getattr(self.food_check, "model", None)
            ),
            design_library=partial(knowledge, DesignEncoder),
        )

    def workflow_for(self, settings):
        if settings == self.registry.defaults:
            return self.workflow
        return GenerateSet(
            self._design_agent(settings),
            self.workflow.vision,
            self.workflow.renderer,
            self.store,
            self.research_for(settings),
        )

    def prepare_demo(self):
        if self.store.shared:
            with self.store.demo():
                row = self.store.get("demo")
                if row and row["state"] == "done" and self.store.has_scene("demo"):
                    return
                with self.store.staging("demo", "initial"):
                    self.store.create("demo")
                    self.workflow.run(
                        "demo",
                        self.store.workdir("demo"),
                        decode((ASSETS / "headphones.png").read_bytes()),
                        DEMO,
                    )
            return
        existing = self.store.get("demo")
        folder = self.store.root / "demo"
        if (
            existing
            and existing["state"] == "done"
            and all(
                (folder / f"{shot.kind}{suffix}.jpg").is_file()
                for shot in existing["plan"].shots
                for suffix in ("", "-small")
            )
            and (folder / "scene.jpg").stat().st_mtime
            >= max(
                (ROOT / "app/infrastructure/rendering/compositor.py").stat().st_mtime,
                (ASSETS / "daylight.png").stat().st_mtime,
                (ASSETS / "headphones.png").stat().st_mtime,
            )
        ):
            return
        self.store.create("demo")
        self.workflow.run("demo", folder, decode((ASSETS / "headphones.png").read_bytes()), DEMO)

    def submit(self, job_id, image, brief, route, direction=None, extras=None):
        workflow = self.workflow_for(route.settings)
        lookup = None
        if route.search_mode and brief.search:
            lookup = partial(ProductTurn.lookup_for_job, self, route, image)
        self.store.create(job_id)
        task = self.pool.submit(
            copy_context().run,
            workflow.run,
            job_id,
            self.store.root / job_id,
            image,
            brief,
            direction,
            reference_lookup=lookup,
            extras=extras,
        )
        task.add_done_callback(lambda _: self.slots.release())
