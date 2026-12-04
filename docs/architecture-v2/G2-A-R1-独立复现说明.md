# G2-A-R1 独立复现说明

> 目标：在**干净检出**中按本文步骤复现 G2-A 的解析环境、主环境与测试。
> 原则：不提交虚拟环境、不提交运行产物；解析 env 与 artifacts 都可由本文命令重建。
> 本次验证时间：2026-12-05　验证提交：`fd7d0e5`（代码修复提交）

---

## 1. 干净检出

```bash
git archive HEAD | tar -x -C /tmp/g2a-clean
cd /tmp/g2a-clean
```

仓库**不包含**：
- `.venv/`（主环境）
- `.parse-envs/`（解析器环境）
- `artifacts/`（解析运行产物）

这些都由下面步骤生成，不应提交到 Git。

## 2. 解析器环境（PyMuPDF / pdfplumber）

uv 管理的 CPython 3.12.12 可复用（无需重新下载 Python）：

```bash
UV_PY=~/.local/share/uv/python/cpython-3.12.12-macos-aarch64-none/bin/python3
uv venv --python "$UV_PY" .parse-envs/pymupdf/.venv
uv pip sync --python .parse-envs/pymupdf/.venv/bin/python \
  --require-hashes env/locks/pymupdf.lock

uv venv --python "$UV_PY" .parse-envs/pdfplumber/.venv
uv pip sync --python .parse-envs/pdfplumber/.venv/bin/python \
  --require-hashes env/locks/pdfplumber.lock
```

说明：
- 锁文件含 sha256（`--require-hashes` 语义），版本固定；
- 三个解析环境互不共享 site-packages；
- 若本机无该 Python 路径：`uv python install 3.12.12` 后重试。

## 3. 主环境

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
```

主环境只装后端/测试依赖（psycopg、PyYAML、pytest、pgserver）；解析器依赖不进入主环境。

## 4. 生成 artifacts（单文档解析链）

```bash
OUT=$(mktemp -d)
.parse-envs/pymupdf/.venv/bin/python env/control/run_parse.py \
  --parser pymupdf --input tests/fixtures/p1/P1.pdf --outdir "$OUT" \
  --expect-sha256 9a4859c20ef65507b6e35de215bcb4ff8ab82bd80dd7fa5bea9681abd60c9379
.parse-envs/pymupdf/.venv/bin/python env/control/normalize.py --rundir "$OUT"
.parse-envs/pymupdf/.venv/bin/python env/control/chunking.py --rundir "$OUT"
ls "$OUT/raw" "$OUT/normalized" "$OUT/chunks"
```

产物位于临时目录（或 CLI 的 `artifacts/g2a/<run_id>`），**不进 Git**；测试会自动生成并清理。

## 5. 运行测试

```bash
.venv/bin/python -m pytest -q tests/test_g2a.py
.venv/bin/python -m pytest -q          # 全量
```

G2-A 测试使用 pgserver 临时集群（`tests/conftest.py` 身份守卫），不会连接持久库。

## 6. 独立探针（B1/B2、C1、C2）

```bash
.venv/bin/python scripts/probe_g2a_r1.py
```

输出 JSON 并写 `env/evidence/g2a-r1-probe.json`；退出码 0 表示四项复验全部通过。

## 7. 本次干净检出验证结果（实测）

| 步骤 | 结果 |
|---|---|
| `git archive HEAD`（`fd7d0e5`）解压 | 成功 |
| uv 创建 pymupdf 3.12.12 环境 + `--require-hashes` 同步 | 成功 |
| 干净检出跑 run_parse→normalize→chunking | 成功（生成 `chunks/chunks.json`） |
| `python3 -m venv .venv` + `pip install -r requirements-dev.txt` | 成功 |
| 干净检出 `pytest tests/test_g2a.py` | **23 passed** |

> 验证目录为临时目录（`/tmp/g2a-clean-*`），验证后不进入 Git；主仓库 `.venv`/`.parse-envs`/`artifacts` 未被修改。

## 8. NOT CHECKED

- 全量 444 项测试在干净检出中的复跑（仅复跑 G2-A 子集；主仓库全量已跑 444 passed）；
- pdfplumber 环境在干净检出中的安装（命令与 pymupdf 同构，本次未重建）；
- 生产 Docker 部署路径（本机无 Docker）。
