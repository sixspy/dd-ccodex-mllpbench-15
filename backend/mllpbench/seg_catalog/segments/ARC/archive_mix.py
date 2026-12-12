"""切口 15 · 段型 ARC · archive_mix（封存归档与在途混列禁亮齐套）。"""
from __future__ import annotations

CUT_ID = 15
SEG_TYPE = "ARC"
SLUG = "archive_mix"
TITLE = "归档册与在途混读"
SYMPTOM = "错乱 MSH 归档标志字节致封存帧与在途活帧拼接混列"
H3_AXIS = "禁混列 vs 分列齐套同源"


def wired() -> bool:
    return True


def fault_card() -> dict:
    return {
        "cut_id": CUT_ID,
        "seg_type": SEG_TYPE,
        "slug": SLUG,
        "title": TITLE,
        "symptom": SYMPTOM,
        "h3_axis": H3_AXIS,
        "wired": wired(),
    }
