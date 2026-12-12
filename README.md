# MLLPBench 医院 HL7/MLLP 接口机母仓

**所属领域**：系统与存储 · 畸形字节流对抗编解码  
**场景**：住院系统集成 · HL7 v2 文本经 MLLP 帧界（`0x0B` … `0x1C 0x0D`）进出；消息**落地册**与**拒收廊**分轨。

与 `50-walseg`（WAL 页式段卷）、`pulsegrid` / `ribwave` / `drumcan` 线**架构正交**：本仓不使用 WAL 页或槽本，切口通过 **段型目录**（`seg_catalog/segments/<段型>/`）发现登记。

## 一键起栈

```bash
docker compose up -d --build
```

浏览器打开：`http://127.0.0.1:15440/`  
默认值班账号：`mllp01` / `mllp01`

## 本地开发（秒级 pytest）

```powershell
cd projects/51-mllpbench
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
$env:PYTHONPATH="backend"
$env:MLLPBENCH_DB="data/mllpbench.sqlite"
$env:MLLPBENCH_FIXTURES="fixtures"
uvicorn mllpbench.app:app --host 127.0.0.1 --port 15426
```

另开终端：

```powershell
pytest -q
python scripts/count_loc.py
```

## 目录要点

| 路径 | 说明 |
| --- | --- |
| `backend/mllpbench/framing/` | MLLP 编解码与字节流扫描 |
| `backend/mllpbench/hl7/` | 段扫描、转义、校验 |
| `backend/mllpbench/router/` | 院内路由档案与环检测 |
| `backend/mllpbench/ledger/` | 落地册 / 拒收廊 / 归档读 |
| `backend/mllpbench/hl7/archive_flag.py` | 切口 15 · MSH 归档标志解析与混列检测 |
| `backend/mllpbench/store/repos.py` | 仓储层（含拆解廊、分列齐套同源快照） |
| `backend/mllpbench/seg_catalog/` | **段型目录**切口登记（15 切口，`archive_mix` 已接线） |
| `static/` | Vue3 控制台：拒收廊、落地册、入站大厅、段型目录 |
| `fixtures/` | 患者名册、归档 HL7 样本 |

## 环境变量

- `MLLPBENCH_DB`：SQLite 路径（默认 `data/mllpbench.sqlite`）
- `MLLPBENCH_FIXTURES`：种子目录（默认 `fixtures`）

## 切口空桩（段型目录）

共 15 个 slug，见 `ops/plans/50-52_系统存储_畸形字节流_三仓切口规划.md` 中 `51-mllpbench` 表；默认 `wired()` 为 `false`，作为各功能题切口。

## 切口 15 · 封存归档与在途混列禁亮齐套（mllpbench-15）

**复现样本**：`fixtures/bytes/ml_arc_15_concat.mllp.b64`（封存陈单 + 在途活单拼接于同一帧）、
`fixtures/bytes/ml_arc_15_flagcorrupt.mllp.b64`（MSH-11 归档标志字节被 0x1B 控制字节错译），
明文见 `fixtures/hl7_samples/ml_arc_15_mixed.hl7`。

**院内落册口径（落地后禁止改口）**：

- 归档标志取 **MSH-11**：`A`=封存陈单（→ 封存册 `archive_ledger`），`P`/`T`/`D`=在途活单（→ 在途落地册 `messages`）。
- 下列任一情形判为**混列帧**，一律**不得**落入封存册或在途落地册，只能进**拆解廊**独立版本：
  1. 归档标志字节错乱（空、长度≠1、控制字节、未登记字符）；
  2. 单帧载荷内拼接多个 MSH（封存帧与在途活帧串列）；
  3. 同帧内既有封存（A）又有活单子消息。
- 采用 **乙路径**：混列帧原始字节先归入拒收廊待拆解独立版本（`quarantine` 表），
  分列齐套灯保持熄灭；待值班核明归属、重签新版本并**重跑全量解析**通过后，
  再按各子消息自身归属**分别**写入封存册或在途落地册（日志标志错乱者采用值班核定归属）。
- **甲路径等效保证**：检出混列风险当场硬拒、不留草稿；封存册与在途落地册严格分表分视图，在途侧零增混入。

**三处读数同源**：封存台账、在途落地册、分列齐套三盏灯全部来自 `GET /api/split_view`
的同一 `SplitIntegrityRepo` 快照；只要拆解廊尚有 pending 或任一侧发生混册泄漏，
三灯同步熄灭——缺一处仍绿视为假绿、判失败。

**并发与压测**：多语句写入串行加锁 + 事务；重签用 CAS（`pending→resigned`）保证同一混列帧
并发重签只落册一次；`GET /api/split_view` 走只读快照锁，单次读数在检验科预算内。

**核对页面核验序**：值班登录 → 拒收廊（含拆解廊/封存台账）→ 落地册（live 册 + 封存台账分列）
→ 入站大厅（注入 ML-ARC-15 混列样本）→ 段型目录。

### 动态核对（不靠静态阅读源码）

```bash
# 单元 + API + 并发 + 压测 + jsdom 端到端视图核对
pytest -q
```

`tests/test_dom_e2e.py` 会自起 uvicorn，用 jsdom 加载真实 Vue 视图，断言：
初始三灯全绿 → 注入混列样本后三灯同源全灭 → 待核项出现在拆解廊 → 重签后三灯回绿、
且封存陈单不出现在在途落地册视图。缺 node/jsdom 时自动跳过。