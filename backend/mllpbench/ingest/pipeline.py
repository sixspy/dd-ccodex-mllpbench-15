"""接收管线：MLLP 解帧 → 归档标志混列检测 → HL7 扫描 → 路由 → 落册。"""

from __future__ import annotations

import json
import threading
from dataclasses import dataclass, field

from mllpbench.framing.constants import CR, EB, SB
from mllpbench.framing.mllp_codec import MllpFrameError, unwrap_lenient, wrap_hl7_body
from mllpbench.framing.stream_scanner import scan_stream
from mllpbench.hl7.archive_flag import (
    CLASS_SEALED,
    analyze_message,
    ownership_for,
    split_submessages,
)
from mllpbench.hl7.scanner import Hl7ScanError, scan_message
from mllpbench.hl7.validators import (
    validate_ack_code,
    validate_obr_chain,
    validate_pid_registered,
    validate_structure,
    validate_version,
)
from mllpbench.ledger.book import LandingBook
from mllpbench.ledger.status_codes import (
    ARCHIVED,
    IN_TRANSIT,
    LANDED,
    QUARANTINED,
    REJECTED,
)
from mllpbench.router.engine import RouterEngine
from mllpbench.settings import QUEUE_HARD_LIMIT, QUEUE_SOFT_LIMIT
from mllpbench.store.repos import (
    ArchiveBookRepo,
    PatientRepo,
    QuarantineRepo,
    QueueStatsRepo,
    RejectRepo,
    dumps_issues,
)

# 并发写出护栏：拆解廊 + 封存/在途双册 的多语句写入串行化，避免并发拉取混读视图时
# 两条链路都点亮齐套。
_WRITE_GUARD = threading.RLock()


@dataclass
class IngestReport:
    frames: int = 0
    message_id: int | None = None
    control_id: str = ""
    status: str = ""
    issues: list[str] = field(default_factory=list)
    route_profile: str = ""
    next_hop: str = ""
    quarantine_id: int | None = None
    report: str = ""  # accepted | quarantined | rejected


class IngestPipeline:
    def __init__(self, store) -> None:
        self.store = store
        self.book = LandingBook(store)
        self.patients = PatientRepo(store)
        self.rejects = RejectRepo(store)
        self.queue = QueueStatsRepo(store)
        self.router = RouterEngine()
        self.quarantine = QuarantineRepo(store)
        self.archive = ArchiveBookRepo(store)

    def ingest_bytes(self, blob: bytes, *, source_facility: str = "LAB") -> list[IngestReport]:
        scan = scan_stream(blob)
        reports: list[IngestReport] = []
        for frame in scan.frames:
            report = self.ingest_frame(frame, source_facility=source_facility)
            reports.append(report)
        if scan.leftover:
            # 未成帧的尾缀也走检测：可能是被截断的混列帧，不能静默丢弃。
            reports.append(
                self._quarantine_raw(
                    scan.leftover,
                    reason="frame_leftover",
                    issues=scan.issues or ["unframed_leftover"],
                )
            )
        if scan.issues and not reports:
            rep = IngestReport(issues=scan.issues, status=REJECTED, report="rejected")
            reports.append(rep)
        return reports

    def ingest_frame(self, frame, *, source_facility: str = "LAB") -> IngestReport:
        """按 MLLP 帧原文（含 SB/EB）判定混列；混列帧整帧原始字节进拆解廊。"""
        return self._ingest_payload(
            frame.payload,
            raw_frame=bytes(frame.raw),
            source_facility=source_facility,
        )

    def ingest_text(self, text: str, *, source_facility: str = "LAB") -> IngestReport:
        raw = wrap_hl7_body(text)
        return self._ingest_payload(
            text.encode("utf-8"),
            raw_frame=raw,
            source_facility=source_facility,
        )

    def _ingest_payload(
        self, payload: bytes, *, raw_frame: bytes, source_facility: str
    ) -> IngestReport:
        text = payload.decode("utf-8", errors="replace")
        analysis = analyze_message(text)
        if analysis.mixed:
            return self._quarantine_mixed(text, analysis, raw_frame, source_facility)
        return self._ingest_clean(text, source_facility=source_facility)

    def _quarantine_mixed(self, text, analysis, raw_frame, source_facility) -> IngestReport:
        report = IngestReport(
            frames=1,
            control_id=analysis.control_id,
            status=QUARANTINED,
            report="quarantined",
            issues=list(analysis.reasons),
        )
        with _WRITE_GUARD, self.store.atomic():
            item_id = self.quarantine.add(
                control_id=analysis.control_id,
                reason="+".join(analysis.reasons),
                raw_bytes=raw_frame,
                detail=json.dumps(analysis.as_dict(), ensure_ascii=False),
            )
        report.quarantine_id = item_id
        # 拆解廊与落地册分表；在途侧零增——这里绝不写 messages / archive_ledger。
        return report

    def _quarantine_raw(self, raw_frame: bytes, *, reason: str, issues: list[str]) -> IngestReport:
        report = IngestReport(
            frames=0,
            status=QUARANTINED,
            report="quarantined",
            issues=list(issues),
        )
        with _WRITE_GUARD, self.store.atomic():
            item_id = self.quarantine.add(
                control_id="",
                reason=reason,
                raw_bytes=raw_frame,
                detail=json.dumps({"issues": issues}, ensure_ascii=False),
            )
        report.quarantine_id = item_id
        return report

    def _ingest_clean(self, text: str, *, source_facility: str = "LAB") -> IngestReport:
        report = IngestReport(frames=1)
        try:
            msg = scan_message(text)
        except Hl7ScanError as err:
            report.issues.append(str(err))
            self.rejects.add("", "hl7_scan", str(err))
            report.status = REJECTED
            report.report = "rejected"
            return report
        control_id = msg.control_id()
        report.control_id = control_id
        report.issues.extend(msg.issues)
        report.issues.extend(validate_structure(msg))
        report.issues.extend(validate_version(msg))
        report.issues.extend(validate_pid_registered(msg, self.patients.all_ids()))
        report.issues.extend(validate_obr_chain(msg))
        decision = self.router.decide(msg, source_facility=source_facility)
        report.route_profile = decision.profile_code
        report.next_hop = decision.next_hop
        report.issues.extend(decision.issues)

        # 归属：干净单子消息（非混列）按归档标志分册。
        analysis = analyze_message(text)
        ownership = ownership_for(analysis.messages[0]) if analysis.messages else ""
        sealed = ownership == CLASS_SEALED

        if sealed:
            # 封存陈单绝不进入在途落地册（在途侧零增混入）：干净则入封存册，
            # 有瑕疵则只进拒收廊供复盘，不写 messages。
            if decision.accepted and not report.issues:
                with _WRITE_GUARD, self.store.atomic():
                    message_id = self.archive.add(
                        control_id=control_id or f"anon-{len(text)}",
                        message_type=msg.message_type(),
                        payload_text=text,
                        archived_at=self._now(),
                    )
                report.message_id = message_id
                report.status = ARCHIVED
                report.report = "accepted"
                return report
            with _WRITE_GUARD, self.store.atomic():
                self.rejects.add(
                    control_id,
                    "sealed_validate",
                    json.dumps(report.issues or ["sealed_rejected"], ensure_ascii=False),
                )
            report.status = REJECTED
            report.report = "rejected"
            return report

        # 在途活单：保持原落册口径。
        status = IN_TRANSIT if decision.accepted else REJECTED
        if decision.accepted and not report.issues:
            status = LANDED

        with _WRITE_GUARD, self.store.atomic():
            depth = self.book.messages.count_in_transit()
            self.queue.bump_depth(depth + 1)
            if depth >= QUEUE_SOFT_LIMIT:
                report.issues.append("quota_soft")
            if depth >= QUEUE_HARD_LIMIT:
                report.issues.append("quota_hard")

            message_id = self.book.record_inbound(
                control_id=control_id or f"anon-{len(text)}",
                message_type=msg.message_type(),
                payload_text=text,
                route_profile=decision.profile_code,
                status=status,
                issues_json=dumps_issues(report.issues),
                ledger_class="live",
            )
            if status == REJECTED:
                self.rejects.add(
                    control_id,
                    "route_or_validate",
                    json.dumps(report.issues, ensure_ascii=False),
                )
        report.message_id = message_id
        report.status = status
        report.report = "rejected" if status == REJECTED else "accepted"
        return report

    def resign_quarantine(
        self, item_id: int, *, owner: str, source_facility: str = "LAB"
    ) -> IngestReport:
        """值班核明归属后重签新版本：重跑全量解析，按归属分别写入封存或落地册。

        owner: ``live`` 或 ``sealed``。用于归档标志字节错乱、归属未定的子消息；
        标志清晰可辨的子消息一律按其自身归属「分别写入」对应册，不被 owner 覆盖。
        任一子消息解析不过则整条继续挂起，绝不半写。
        """
        item = self.quarantine.by_id(item_id)
        if item is None:
            return IngestReport(status=REJECTED, report="rejected", issues=["quarantine_missing"])
        if item.get("state") != "pending":
            return IngestReport(
                status=QUARANTINED,
                report="quarantined",
                issues=["quarantine_not_pending"],
                quarantine_id=item_id,
            )
        raw = item["raw_bytes"]
        if isinstance(raw, str):  # 防御：某些驱动可能以文本返回
            raw = raw.encode("latin-1", errors="replace")
        payload = _strip_frame(raw)
        text = payload.decode("utf-8", errors="replace")

        analysis = analyze_message(text)
        if owner not in (CLASS_SEALED, "live"):
            return IngestReport(
                status=QUARANTINED,
                report="quarantined",
                issues=["ownership_invalid"],
                quarantine_id=item_id,
            )

        # 逐子消息定归属并重跑全量解析（扫描 + 校验 + 路由）。
        issues: list[str] = []
        plan: list[tuple[str, str]] = []  # (sub_text, ownership)
        for sub, sub_analysis in zip(split_submessages(text), analysis.messages):
            try:
                msg = scan_message(sub)
            except Hl7ScanError as err:
                issues.append(f"resign_scan:{err}")
                continue
            sub_issues: list[str] = []
            sub_issues.extend(msg.issues)
            sub_issues.extend(validate_structure(msg))
            sub_issues.extend(validate_version(msg))
            sub_issues.extend(validate_pid_registered(msg, self.patients.all_ids()))
            sub_issues.extend(validate_obr_chain(msg))
            decision = self.router.decide(msg, source_facility=source_facility)
            sub_issues.extend(decision.issues)
            if sub_issues:
                issues.extend(sub_issues)
                continue
            # 归属：归档标志清晰则用其自身归属，错乱则采用值班核定的 owner。
            resolved = owner if sub_analysis.flag.corrupt else ownership_for(sub_analysis)
            if resolved not in (CLASS_SEALED, "live"):
                issues.append("ownership_unresolved")
                continue
            plan.append((sub, resolved))

        if issues or not plan:
            detail = json.dumps(issues or ["resign_empty"], ensure_ascii=False)
            with _WRITE_GUARD, self.store.atomic():
                # 解析不通过：保持 pending（灯仍灭），仅更新拆解说明，绝不落册。
                self.quarantine.stamp_detail(item_id, detail=detail)
            return IngestReport(
                status=QUARANTINED,
                report="quarantined",
                issues=issues or ["resign_empty"],
                quarantine_id=item_id,
            )

        sealed_n = sum(1 for _, own in plan if own == CLASS_SEALED)
        live_n = len(plan) - sealed_n
        with _WRITE_GUARD, self.store.atomic():
            # 先原子认领（CAS pending→resigned）；并发重签只有一路成功，杜绝双写。
            if not self.quarantine.claim_pending(item_id):
                return IngestReport(
                    status=QUARANTINED,
                    report="quarantined",
                    issues=["quarantine_not_pending"],
                    quarantine_id=item_id,
                )
            for sub, own in plan:
                msg = scan_message(sub)
                if own == CLASS_SEALED:
                    self.archive.add(
                        control_id=msg.control_id() or f"resigned-{item_id}",
                        message_type=msg.message_type(),
                        payload_text=sub,
                        archived_at=self._now(),
                    )
                else:
                    self.book.record_inbound(
                        control_id=msg.control_id() or f"resigned-{item_id}",
                        message_type=msg.message_type(),
                        payload_text=sub,
                        route_profile=self.router.decide(
                            msg, source_facility=source_facility
                        ).profile_code,
                        status=LANDED,
                        issues_json="[]",
                    )
            self.quarantine.stamp_detail(
                item_id, detail=json.dumps({"sealed": sealed_n, "live": live_n})
            )
        status = ARCHIVED if live_n == 0 else (LANDED if sealed_n == 0 else LANDED)
        return IngestReport(
            status=status,
            report="accepted",
            quarantine_id=item_id,
            control_id=analysis.control_id,
        )

    def ingest_ack_only(self, text: str) -> IngestReport:
        report = IngestReport(frames=1)
        try:
            msg = scan_message(text)
        except Hl7ScanError as err:
            report.issues.append(str(err))
            report.report = "rejected"
            return report
        msa = msg.segment("MSA")
        if msa is None:
            report.issues.append("ack_without_msa")
        else:
            code = msa.fields[1] if len(msa.fields) > 1 else ""
            report.issues.extend(validate_ack_code(code))
        control_id = msg.control_id()
        report.control_id = control_id
        parent = self.book.by_control(control_id)
        if parent is None:
            report.issues.append("ack_without_msg")
        report.report = "rejected" if report.issues else "accepted"
        return report

    def wrap_preview(self, text: str) -> dict:
        try:
            raw = wrap_hl7_body(text)
        except MllpFrameError as err:
            return {"ok": False, "error": str(err)}
        frame, rest, warnings = unwrap_lenient(raw)
        return {
            "ok": True,
            "byte_length": len(raw),
            "warnings": warnings,
            "rest_length": len(rest),
            "frame_bytes": len(frame.payload) if frame else 0,
        }

    @staticmethod
    def _now() -> str:
        from datetime import datetime, timezone

        return datetime.now(timezone.utc).isoformat()


def _strip_frame(raw: bytes) -> bytes:
    """去掉 MLLP 的 SB 前缀与 EB(CR) 尾缀，得到裸 HL7 载荷。"""
    data = raw
    if data.startswith(bytes([SB])):
        data = data[1:]
    end = data.find(bytes([EB]))
    if end != -1:
        data = data[:end]
    return data
