# Docling 宿主机批处理

在仓库根目录执行。使用已有工作台 Python 3.12。独立环境及其 torch 依赖只装在本目录。

```sh
uv venv --python .venv/bin/python host/docling/.venv
uv pip install --python host/docling/.venv/bin/python -r host/docling/requirements.txt
```

模型根目录默认 `/Volumes/Lexar/fin-workbench-data/models/docling/`。本机已备 Heron 版面模型、TableFormer 和 RapidOCR 的中文 torch 权重；启动时使用离线模式。外盘无法提供模型时，可将已有模型放入被 git 忽略的 `host/docling/.cache/`，并设置 `DOCLING_ARTIFACTS_PATH` 指向该目录。只读归档 PDF 的挂载目录仍由 `PDF_ARCHIVE_DIR` 指定。

设定测试库的 `DATABASE_URL` 后运行 `.venv/bin/python -m backend.parsing prepare --engine docling`。工作进程只接收经工作台校验过的原件字节；Python 依赖、模型、解析后的全文均在公开仓库外或被忽略。重复执行相同命令从下一份未完成的原件继续。
