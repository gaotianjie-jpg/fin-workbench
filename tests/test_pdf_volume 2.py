"""用仓内空目录代替盘符，验证无盘和失效挂载的读写边界。"""

import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import pytest

from backend.catalog import __main__ as collector
from backend.catalog import pdf_volume
from backend.extraction.pages import OriginalUnavailable, read_pages

ROOT = Path(__file__).resolve().parents[1]


def test_absent_host_mount_does_not_create_local_archive():
    with TemporaryDirectory(dir=ROOT) as temp:
        disk = Path(temp) / "Lexar"
        disk.mkdir()  # 拔盘时残留的同名空目录。
        archive = disk / "fin-workbench-data" / "pdfs"
        with (
            patch.object(pdf_volume, "VOLUME", disk),
            patch.dict(os.environ, PDF_ARCHIVE_DIR=str(archive)),
            patch.object(sys, "argv", ["pdf_volume"]),
        ):
            pdf_volume.main()
            with patch.object(sys, "argv", ["pdf_volume", "--required"]), pytest.raises(SystemExit) as exc:
                pdf_volume.main()
            assert exc.value.code == 1
            assert not archive.parent.exists()


def test_cli_stops_before_accessing_database_or_source(capsys):
    with (
        patch.object(pdf_volume, "mounted", return_value=False),
        patch.object(sys, "argv", ["catalog", "--start", "2025-04-29", "--end", "2025-04-29", "--pdf", "all"]),
        patch.object(collector, "CatalogSource") as source,
        pytest.raises(SystemExit) as exc,
    ):
        collector.main()
    assert exc.value.code == 1
    assert "请插上 Lexar 外置盘" in capsys.readouterr().err
    source.assert_not_called()


def test_api_reports_missing_drive_and_missing_file_separately():
    archive = {"local_path": "pdfs/" + "0" * 64 + ".pdf", "sha256": "0" * 64,
               "announcement_time_ms": 1741060800123}
    with TemporaryDirectory(dir=ROOT) as temp, patch.dict(os.environ, PDF_ARCHIVE_DIR=temp):
        root = Path(temp)
        for is_mounted in (False, True):  # 后者模拟宿主机拔盘、容器挂载项尚在但盘标已消失。
            with patch.object(pdf_volume, "mounted", return_value=is_mounted), pytest.raises(OriginalUnavailable) as exc:
                read_pages(archive)
            assert (exc.value.status_code, exc.value.detail) == (503, "请插上 Lexar 外置盘")
        (root / pdf_volume.MARKER).write_bytes(pdf_volume.SIGNATURE)
        with patch.object(pdf_volume, "mounted", return_value=True), pytest.raises(OriginalUnavailable) as exc:
            read_pages(archive)
        assert exc.value.status_code == 409
        assert not (root / "2025").exists()


def test_host_initializes_only_on_external_device(capsys):
    with TemporaryDirectory(dir=ROOT) as temp:
        disk = Path(temp) / "Lexar"
        disk.mkdir()
        archive = disk / "custom" / "pdfs"
        with (
            patch.object(pdf_volume, "VOLUME", disk),
            patch.dict(os.environ, PDF_ARCHIVE_DIR=str(archive)),
            patch.object(Path, "is_mount", return_value=True),
            patch.object(sys, "argv", ["pdf_volume"]),
        ):
            # 检查挂载与打开目录之间拔盘时，打开的是与父目录同设备的残留路径。
            pdf_volume.main()
            assert not archive.exists()
            assert capsys.readouterr().out == ""
            with patch.object(os, "fstat") as stat:
                stat.return_value.st_dev = -1
                pdf_volume.main()
                pdf_volume.main()
            assert capsys.readouterr().out.splitlines() == ["-f infra/pdf-volume.yaml"] * 2
            assert (archive / pdf_volume.MARKER).read_bytes() == pdf_volume.SIGNATURE
