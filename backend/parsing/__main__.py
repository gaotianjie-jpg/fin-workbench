"""课前装载和解析，按原件校验码、工具和版本逐份提交断点。"""

import argparse
import base64
import hashlib
import io
import json
import os
import subprocess
import time
from contextlib import ExitStack, contextmanager
from pathlib import Path

from psycopg.types.json import Jsonb

from backend.common import db
from backend.extraction import load_announcement, open_original
from backend.parsing.adapters import pdfplumber_document
from backend.parsing.service import DEFAULT_GOLD, ENGINES, VERSIONS, load_gold, record_metrics

HOST = Path(__file__).resolve().parents[2] / "host/docling"
ARTIFACTS = Path("/Volumes/Lexar/fin-workbench-data/models/docling")


@contextmanager
def docling_worker():
    cache = Path(os.getenv("DOCLING_ARTIFACTS_PATH", ARTIFACTS))
    if not cache.is_dir():
        raise RuntimeError(f"缺少 Docling 本机模型目录 {cache}")
    env = {
        **os.environ,
        "DOCLING_ARTIFACTS_PATH": str(cache),
        "HF_HUB_OFFLINE": "1",
        "TRANSFORMERS_OFFLINE": "1",
        "HF_HOME": str(cache),
        "TORCH_HOME": str(cache),
    }
    with subprocess.Popen(
        [HOST / ".venv/bin/python", HOST / "worker.py"],
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
    ) as process:

        def parse(raw):
            process.stdin.write(base64.b64encode(raw) + b"\n")
            process.stdin.flush()
            line = process.stdout.readline()
            if not line:
                raise RuntimeError(f"Docling 宿主机进程退出，状态 {process.wait()}")
            return json.loads(line)

        try:
            yield parse
        finally:
            process.stdin.close()


def prepare(tables, engines):
    docs = {t["announcement_id"]: t["sha256"] for t in tables}
    with ExitStack() as stack:
        parse_docling = None
        for engine in engines:
            for ann, sha in docs.items():
                with db.connect() as conn:
                    exists = conn.execute(
                        """
                        SELECT 1 FROM parser_results WHERE sha256=%s AND engine=%s AND version=%s
                    """,
                        (sha, engine, VERSIONS[engine]),
                    ).fetchone()
                    if exists:
                        continue
                    item = load_announcement(ann, conn)
                if item is None or item["sha256"] != sha:
                    raise ValueError(f"{ann} 的归档校验码已变化，请复核金标")
                with open_original(item) as stream:
                    raw = stream.read()
                if hashlib.sha256(raw).hexdigest() != sha:
                    raise ValueError(f"{ann} 的原件字节与校验码不一致")
                if engine == "docling":
                    if parse_docling is None:
                        parse_docling = stack.enter_context(docling_worker())
                    result = parse_docling(raw)
                else:
                    start = time.perf_counter()
                    document = pdfplumber_document(io.BytesIO(raw))
                    result = {"document": document, "elapsed_seconds": time.perf_counter() - start}
                if not result["document"]["pages"]:
                    raise ValueError(f"{ann} 解析后没有页")
                with db.connect() as conn:
                    conn.execute(
                        """
                        INSERT INTO parser_results(sha256, engine, version, document, elapsed_seconds)
                        VALUES (%s,%s,%s,%s,%s) ON CONFLICT(sha256,engine,version) DO NOTHING
                    """,
                        (
                            sha,
                            engine,
                            VERSIONS[engine],
                            Jsonb(result["document"]),
                            result["elapsed_seconds"],
                        ),
                    )
                print(ann, engine, len(result["document"]["pages"]), flush=True)


def main():
    parser = argparse.ArgumentParser(description="按真实金标准备两款解析器的逐页对照")
    parser.add_argument("action", choices=("setup", "prepare", "metrics"))
    parser.add_argument("--gold", type=Path, default=DEFAULT_GOLD)
    parser.add_argument("--engine", choices=ENGINES)
    args = parser.parse_args()
    if args.action != "metrics":
        data = json.loads(args.gold.read_text(encoding="utf-8"))
        with db.connect() as conn:
            digest = load_gold(conn, data)
        print(f"人工参考答案 {digest}，共 {len(data['tables'])} 个逐页表格", flush=True)
        if args.action == "setup":
            return
        prepare(data["tables"], [args.engine] if args.engine else ENGINES)
    with db.connect() as conn:
        print(json.dumps(record_metrics(conn), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
