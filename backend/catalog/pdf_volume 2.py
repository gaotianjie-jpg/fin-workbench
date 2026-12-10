"""核验 Lexar 挂载，只有宿主机确认盘符有效后才创建归档目录。"""

import argparse
import os
from contextlib import contextmanager
from pathlib import Path

VOLUME = Path("/Volumes/Lexar")
CONTAINER_ROOT = Path("/mnt/lexar-pdfs")
MARKER = ".fin-workbench-pdf-volume"
SIGNATURE = b"fin-workbench-pdf-volume-v1\n"
INSERT_DRIVE = "请插上 Lexar 外置盘"
DIRECTORY = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW


class VolumeUnavailable(OSError):
    def __init__(self):
        super().__init__(INSERT_DRIVE)


def pdf_root():
    return Path(os.environ.get("PDF_ARCHIVE_DIR") or VOLUME / "fin-workbench-data" / "pdfs")


def prepare_host(root):
    """按目录描述符逐层创建，拔盘后路径同名的本机目录不会成为写入目标。"""
    if not root.is_relative_to(VOLUME) or root == VOLUME or ".." in root.parts:
        raise ValueError(f"PDF_ARCHIVE_DIR 必须是 {VOLUME} 下的子目录")
    if not VOLUME.is_mount():
        return False
    fd = os.open(VOLUME, DIRECTORY)
    try:
        if os.fstat(fd).st_dev == VOLUME.parent.stat().st_dev:
            return False
        for segment in root.relative_to(VOLUME).parts:
            try:
                os.mkdir(segment, dir_fd=fd)
            except FileExistsError:
                pass
            child = os.open(segment, DIRECTORY, dir_fd=fd)
            os.close(fd)
            fd = child
        try:
            marker = os.open(MARKER, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o666, dir_fd=fd)
        except FileExistsError:
            check_marker(fd)
        else:
            with os.fdopen(marker, "wb") as stream:
                stream.write(SIGNATURE)
    finally:
        os.close(fd)
    return True


def check_marker(fd):
    with os.fdopen(os.open(MARKER, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=fd), "rb") as stream:
        if stream.read(len(SIGNATURE) + 1) != SIGNATURE:
            raise VolumeUnavailable()


def mounted(root):
    if root == CONTAINER_ROOT:
        # Linux 的 ismount 对同文件系统 bind 可能返回 False，按确切挂载点判断。
        with Path("/proc/self/mountinfo").open() as mounts:
            return any(line.split()[4] == str(root) for line in mounts)
    return root.is_relative_to(VOLUME) and ".." not in root.parts and VOLUME.is_mount()


@contextmanager
def open_pdf_root():
    """核验实际挂载点和盘内标记，读写均持有该目录句柄。"""
    root = pdf_root()
    try:
        if not mounted(root):
            raise VolumeUnavailable()
        fd = os.open(root, DIRECTORY)
    except OSError as exc:
        raise VolumeUnavailable() from exc
    try:
        try:
            check_marker(fd)
        except OSError as exc:
            raise VolumeUnavailable() from exc
        yield fd
    finally:
        os.close(fd)


def require_pdf_volume():
    with open_pdf_root():
        pass


def main():
    parser = argparse.ArgumentParser(description="按实际挂载状态选择 PDF 盘。")
    parser.add_argument("--required", action="store_true", help="盘未挂载时返回非零")
    options = parser.parse_args()
    try:
        active = prepare_host(pdf_root())
    except (OSError, ValueError) as exc:
        parser.exit(1, f"PDF 目录初始化失败：{exc}\n")
    if active:
        print("-f infra/pdf-volume.yaml")
    elif options.required:
        parser.exit(1, INSERT_DRIVE + "\n")


if __name__ == "__main__":
    main()
