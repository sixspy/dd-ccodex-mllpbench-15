"""HTTP 路由。"""

from __future__ import annotations

import base64
from pathlib import Path

from fastapi import Body, Depends, FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from mllpbench.api.deps import get_auth, get_store, require_user
from mllpbench.api.help_text import API_HELP, FIELD_HELP
from mllpbench.hl7.message_builder import build_oru_r01
from mllpbench.hl7.segment_lexicon import CLINICAL_NOTES, all_segments, lookup_field_help
from mllpbench.ingest.hex_preview import hex_dump
from mllpbench.ingest.pipeline import IngestPipeline
from mllpbench.ledger.archive_reader import ArchiveReader
from mllpbench.ledger.status_codes import STATUS_LABELS
from mllpbench.router.narratives import ROUTE_NARRATIVES
from mllpbench.router.profiles import PROFILES
from mllpbench.seg_catalog.registry import catalog_summary, list_catalog
from mllpbench.settings import HOST_PORT, MLLPBENCH_FIXTURES, STATIC_DIR
from mllpbench.store.repos import (
    MessageRepo,
    PatientRepo,
    QuarantineRepo,
    QueueStatsRepo,
    RejectRepo,
    SplitIntegrityRepo,
)


class LoginBody(BaseModel):
    login: str
    password: str


class IngestTextBody(BaseModel):
    text: str = Field(..., min_length=1)
    source_facility: str = "LAB"


class IngestBytesBody(BaseModel):
    b64: str
    source_facility: str = "LAB"


class ResignBody(BaseModel):
    owner: str = Field(..., pattern="^(sealed|live)$")
    source_facility: str = "LAB"


def create_app() -> FastAPI:
    app = FastAPI(title="MLLPBench 医院接口机", version="0.1.0")

    @app.on_event("startup")
    def _startup() -> None:
        get_store()

    @app.get("/api/health")
    def health():
        return {"ok": True, "service": "mllpbench", "port": HOST_PORT}

    @app.get("/api/help")
    def help_index():
        return {"api": API_HELP, "fields": FIELD_HELP}

    @app.post("/api/auth/login")
    def login(body: LoginBody):
        result = get_auth().login(body.login, body.password)
        if result is None:
            return {"ok": False, "error": "账号或口令错误"}
        token, profile = result
        return {"ok": True, "token": token, "profile": profile}

    @app.get("/api/auth/me")
    def me(user: dict = Depends(require_user)):
        return {"ok": True, "profile": user}

    @app.get("/api/seg_catalog")
    def seg_catalog(user: dict = Depends(require_user)):
        return {"summary": catalog_summary(), "cuts": list_catalog()}

    @app.get("/api/lexicon/segments")
    def lexicon_segments(user: dict = Depends(require_user)):
        return {"segments": all_segments()}

    @app.get("/api/lexicon/field")
    def lexicon_field(segment: str, index: int, user: dict = Depends(require_user)):
        return {"segment": segment, "index": index, "help": lookup_field_help(segment, index)}

    @app.get("/api/lexicon/notes")
    def lexicon_notes(user: dict = Depends(require_user)):
        return {"notes": CLINICAL_NOTES[:40]}

    @app.get("/api/router/profiles")
    def router_profiles(user: dict = Depends(require_user)):
        return {
            "profiles": [
                {
                    "code": p.code,
                    "title": p.title,
                    "facility": p.facility,
                    "next_hop": p.next_hop,
                    "message_types": list(p.message_types),
                }
                for p in PROFILES
            ],
            "narratives": ROUTE_NARRATIVES[:12],
        }

    @app.get("/api/patients")
    def patients(user: dict = Depends(require_user)):
        store = get_store()
        return {"rows": PatientRepo(store).list()}

    @app.get("/api/queue/stats")
    def queue_stats(user: dict = Depends(require_user)):
        store = get_store()
        stats = QueueStatsRepo(store).snapshot()
        depth = MessageRepo(store).count_in_transit()
        stats["depth"] = depth
        stats["soft_green"] = depth < int(stats.get("soft_limit", 500))
        return stats

    @app.get("/api/messages")
    def messages(status: str | None = None, user: dict = Depends(require_user)):
        """在途落地册（live 册）只读视图：严禁把封存类目混入同一视图。"""
        store = get_store()
        repo = MessageRepo(store)
        if status:
            rows = repo.list_by_status(status, limit=80)
        else:
            rows = store.fetchall(
                "SELECT * FROM messages WHERE ledger_class = 'live' ORDER BY id DESC LIMIT 80"
            )
        rows = [r for r in rows if r.get("ledger_class", "live") == "live"]
        for row in rows:
            row["status_label"] = STATUS_LABELS.get(row["status"], row["status"])
        return {"rows": rows}

    @app.get("/api/rejects")
    def rejects(user: dict = Depends(require_user)):
        store = get_store()
        return {"rows": RejectRepo(store).recent()}

    @app.get("/api/archive")
    def archive(user: dict = Depends(require_user)):
        store = get_store()
        reader = ArchiveReader(store)
        return {"rows": reader.list_archived()}

    @app.get("/api/archive/{archive_id}")
    def archive_payload(archive_id: int, user: dict = Depends(require_user)):
        store = get_store()
        reader = ArchiveReader(store)
        payload = reader.get_payload(archive_id)
        if payload is None:
            return {"ok": False}
        return {"ok": True, "payload_text": payload}

    @app.get("/api/split_view")
    def split_view(user: dict = Depends(require_user)):
        """封存册 vs 在途落地册分列读数（三处灯同源）。

        返回的 sealed / live / split 三处 green 均取自 SplitIntegrityRepo 同一快照，
        前端必须逐处渲染，任一缺失即视为假绿。
        """
        store = get_store()
        return {"ok": True, "readings": SplitIntegrityRepo(store).snapshot()}

    @app.get("/api/quarantine")
    def quarantine_list(user: dict = Depends(require_user)):
        store = get_store()
        repo = QuarantineRepo(store)
        return {"rows": repo.list(), "pending": repo.list_pending()}

    @app.post("/api/quarantine/{item_id}/resign")
    def quarantine_resign(item_id: int, body: ResignBody, user: dict = Depends(require_user)):
        pipe = IngestPipeline(get_store())
        report = pipe.resign_quarantine(
            item_id, owner=body.owner, source_facility=body.source_facility
        )
        return {"ok": report.report != "rejected", "report": report.__dict__}

    @app.post("/api/ingest/text")
    def ingest_text(body: IngestTextBody, user: dict = Depends(require_user)):
        pipe = IngestPipeline(get_store())
        report = pipe.ingest_text(body.text, source_facility=body.source_facility)
        return {"ok": True, "report": report.__dict__}

    @app.post("/api/ingest/bytes")
    def ingest_bytes(body: IngestBytesBody, user: dict = Depends(require_user)):
        raw = base64.b64decode(body.b64.encode("ascii"))
        pipe = IngestPipeline(get_store())
        reports = pipe.ingest_bytes(raw, source_facility=body.source_facility)
        return {
            "ok": True,
            "reports": [item.__dict__ for item in reports],
            "hex_preview": hex_dump(raw, max_bytes=256),
        }

    @app.post("/api/ingest/sample_oru")
    def ingest_sample(user: dict = Depends(require_user)):
        text = build_oru_r01(
            control_id="SAMPLE001",
            patient_id="P10001",
            patient_name="张三",
            placer_order="ORD7788",
            obx_value="6.2",
        )
        pipe = IngestPipeline(get_store())
        report = pipe.ingest_text(text, source_facility="LAB")
        return {"ok": True, "payload_text": text, "report": report.__dict__}

    @app.post("/api/ingest/sample_ml_arc_15")
    def ingest_sample_ml_arc_15(user: dict = Depends(require_user)):
        """加载 ML-ARC-15 复现样本：封存陈单 + 在途活单拼接 / 归档标志字节错译。

        混合样本仅进入拆解廊，落地册与封存册均零写入（在途侧零增混入）。
        """
        b64_dir = MLLPBENCH_FIXTURES / "bytes"
        results = {}
        pipe = IngestPipeline(get_store())
        for label, name in (
            ("concat", "ml_arc_15_concat.mllp.b64"),
            ("flagcorrupt", "ml_arc_15_flagcorrupt.mllp.b64"),
        ):
            path = b64_dir / name
            if not path.is_file():
                results[label] = {"ok": False, "error": "fixture_missing"}
                continue
            raw = base64.b64decode(path.read_text(encoding="ascii").strip())
            reports = pipe.ingest_bytes(raw, source_facility="LAB")
            results[label] = {
                "ok": True,
                "reports": [item.__dict__ for item in reports],
                "hex_preview": hex_dump(raw, max_bytes=256),
            }
        return {"ok": True, "results": results}

    @app.post("/api/tools/wrap")
    def wrap_tool(body: IngestTextBody, user: dict = Depends(require_user)):
        pipe = IngestPipeline(get_store())
        return pipe.wrap_preview(body.text)

    static_root = STATIC_DIR
    if static_root.is_dir():
        app.mount("/assets", StaticFiles(directory=static_root / "assets"), name="assets")

        @app.get("/")
        def index_page():
            return FileResponse(static_root / "index.html")

    return app