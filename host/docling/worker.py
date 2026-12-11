"""只在宿主机独立环境启动。逐份处理标准输入的 PDF，在同一进程复用模型。"""

import base64
import io
import json
import os
import sys
import time
from pathlib import Path

# 标准输出作为逐行 JSON 通道，依赖库的进度条和日志全部走标准错误。
channel = os.fdopen(os.dup(sys.stdout.fileno()), "w", encoding="utf-8")
os.dup2(sys.stderr.fileno(), sys.stdout.fileno())

from docling.datamodel.base_models import ConversionStatus, InputFormat
from docling.datamodel.pipeline_options import PdfPipelineOptions, RapidOcrOptions
from docling.document_converter import DocumentConverter, PdfFormatOption
from docling_core.types.io import DocumentStream

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from backend.parsing.adapters import docling_document


def main():
    model_dir = Path(os.environ["DOCLING_ARTIFACTS_PATH"])
    if not model_dir.is_dir():
        raise SystemExit(f"Docling 离线模型目录不存在：{model_dir}")
    options = PdfPipelineOptions(
        artifacts_path=model_dir,
        do_ocr=True,
        ocr_options=RapidOcrOptions(backend="torch", lang=["ch"]),
    )
    converter = DocumentConverter(
        format_options={InputFormat.PDF: PdfFormatOption(pipeline_options=options)}
    )
    converter.initialize_pipeline(InputFormat.PDF)
    for line in sys.stdin.buffer:
        data = base64.b64decode(line.strip(), validate=True)
        start = time.perf_counter()
        converted = converter.convert(DocumentStream(name="原件.pdf", stream=io.BytesIO(data)))
        if converted.status != ConversionStatus.SUCCESS:
            raise RuntimeError(f"Docling 未完整解析原件：{converted.status}")
        result = docling_document(converted.document)
        print(
            json.dumps(
                {"document": result, "elapsed_seconds": time.perf_counter() - start},
                ensure_ascii=False,
            ),
            file=channel,
            flush=True,
        )


if __name__ == "__main__":
    main()
