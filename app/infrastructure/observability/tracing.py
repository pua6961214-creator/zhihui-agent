"""智绘独立的 OTel Provider。单应用生命周期，禁用全局自动埋点和默认环境变量导出。"""

import base64
import json
import logging
import re
from contextlib import contextmanager
from dataclasses import dataclass, field
from logging.handlers import RotatingFileHandler
from pathlib import Path

import httpx
from opentelemetry.exporter.otlp.proto.common.trace_encoder import encode_spans
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceResponse
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import (
    BatchSpanProcessor,
    SimpleSpanProcessor,
    SpanExporter,
    SpanExportResult,
)
from opentelemetry.sdk.trace.sampling import ALWAYS_ON

from app.application.harness.trace import tracer
from app.domain.design.models import StudioError

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class TraceConfig:
    local: bool = False
    mode: str = "off"
    url: str = field(default="", repr=False)
    secret: str = field(default="", repr=False)
    project: str = field(default="", repr=False)
    public: str = field(default="", repr=False)

    def destination(self):
        if self.mode == "off":
            return None
        try:
            u = httpx.URL(self.url)
            if (
                self.mode not in ("langfuse", "otlp")
                or not u.host
                or u.userinfo
                or u.query
                or u.fragment
                or any(c.isspace() for c in self.url)
                or "\\" in self.url
                or not (
                    u.scheme == "https"
                    or u.scheme == "http"
                    and u.host in ("localhost", "127.0.0.1", "::1")
                )
            ):
                raise ValueError
            headers = {"content-type": "application/x-protobuf"}
            if self.mode == "otlp":
                if not u.path.endswith("/v1/traces"):
                    raise ValueError
                return str(u), headers
            if u.path != "/" or not self.secret or bool(self.project) == bool(self.public):
                raise ValueError
            if not all(
                re.fullmatch(r"[!-~]+", token)
                for token in (self.secret, self.project or self.public)
            ):
                raise ValueError
            if self.project:
                headers.update(
                    {
                        "authorization": "Bearer " + self.secret,
                        "langfuse-project-id": self.project,
                        "x-langfuse-ingestion-version": "4",
                    }
                )
            else:
                token = base64.b64encode(f"{self.public}:{self.secret}".encode()).decode()
                headers["authorization"] = "Basic " + token
            return str(u.copy_with(path="/api/public/otel/v1/traces")), headers
        except (ValueError, httpx.InvalidURL):
            raise StudioError("请核对智绘追踪模式、OTLP 地址或独立的 Langfuse 项目凭据。") from None


class OtlpSink(SpanExporter):
    # 仅发送明确配置的 HTTP/protobuf。禁止从 OTEL_* 继承凭据、代理或自动重定向。
    def __init__(self, url, headers, transport=None):
        self.url = url
        self.headers = headers
        self.transport = transport

    def export(self, spans):
        try:
            data = encode_spans(spans).SerializeToString()
            with httpx.Client(
                timeout=3, trust_env=False, follow_redirects=False, transport=self.transport
            ) as client:
                response = client.post(self.url, headers=self.headers, content=data)
            if (
                response.is_success
                and not ExportTraceServiceResponse.FromString(
                    response.content
                ).partial_success.rejected_spans
            ):
                return SpanExportResult.SUCCESS
        except Exception:  # noqa: BLE001 - 不能回显上报异常或凭据
            log.warning("追踪接收端不可用，业务继续执行")
            return SpanExportResult.FAILURE
        log.warning("追踪导出未完全成功，业务继续执行")
        return SpanExportResult.FAILURE


class LocalSink(SpanExporter):
    """本机限量日志，输出与 OTLP 相同的受控字段，便于开发时按 trace_id 查找。"""

    def __init__(self, root: Path):
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.file = RotatingFileHandler(
            root / "spans.jsonl",
            maxBytes=5 * 1024 * 1024,
            backupCount=3,
            encoding="utf-8",
            delay=True,
        )

    def export(self, spans):
        try:
            for span in spans:
                row = {
                    "trace_id": f"{span.context.trace_id:032x}",
                    "span_id": f"{span.context.span_id:016x}",
                    "parent_id": f"{span.parent.span_id:016x}" if span.parent else "",
                    "name": span.name,
                    "start_ns": span.start_time,
                    "ms": round((span.end_time - span.start_time) / 1e6, 2),
                    "status": span.status.status_code.name,
                    "attributes": dict(span.attributes),
                }
                self.file.handle(
                    logging.makeLogRecord({"msg": json.dumps(row, ensure_ascii=False)})
                )
            return SpanExportResult.SUCCESS
        except Exception:  # noqa: BLE001 - 记录失败不可中断业务
            log.warning("本机追踪文件写入失败")
            return SpanExportResult.FAILURE

    def shutdown(self):
        self.file.close()


class Telemetry:
    def __init__(self, cfg, transport=None):
        destination = cfg.tracing.destination()
        self.provider = TracerProvider(
            sampler=ALWAYS_ON,
            shutdown_on_exit=False,
            resource=Resource({"service.name": "mopian-agent"}),
        )
        if cfg.tracing.local:
            try:
                self.provider.add_span_processor(
                    SimpleSpanProcessor(LocalSink(cfg.data / "traces"))
                )
            except OSError:
                log.warning("无法初始化智绘本地追踪目录")
        if destination:
            self.provider.add_span_processor(
                BatchSpanProcessor(
                    OtlpSink(*destination, transport=transport),
                    schedule_delay_millis=1000,
                    max_queue_size=1024,
                    max_export_batch_size=128,
                )
            )
        self.instrument = self.provider.get_tracer("mopian")

    @contextmanager
    def bind(self):
        token = tracer.set(self.instrument)
        try:
            yield
        finally:
            tracer.reset(token)

    def close(self):
        self.provider.shutdown()
