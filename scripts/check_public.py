"""检查待公开的文件。暂存检查使用 Git 对象中的内容。"""

import argparse
import os
import re
import subprocess
import sys
from pathlib import Path

MAX_SIZE = 5 * 1024 * 1024
DUPLICATE = re.compile(r" [0-9]+(\.[^./]+)*$")
DEFAULT_DENYLIST = Path.home() / ".config/fin-workbench/private-denylist.txt"


def git(*args):
    return subprocess.check_output(["git", *args])


def review(staged, denylist):
    names = []
    if denylist.exists():
        names = [
            line.strip().casefold()
            for line in denylist.read_text(encoding="utf-8-sig").splitlines()
            if line.strip() and not line.lstrip().startswith("#")
        ]
    if staged:
        files = git("diff", "--cached", "--name-only", "-z", "--diff-filter=ACMRT")
    else:
        files = git("ls-files", "--cached", "--others", "--exclude-standard", "-z")

    errors = 0
    for raw in filter(None, files.split(b"\0")):
        name = os.fsdecode(raw)
        path = Path(name)
        lower = path.name.casefold()
        # 任何分支的输出都只报告原因，命中私有词时避免回显名称或原文。
        reason = None
        if any(word in name.casefold() for word in names):
            reason = "路径含私有名单词条"
        elif DUPLICATE.search(path.name):
            # 网盘同步冲突或访达复制留下的"名字 2.py"这类副本：删掉它，保留不带数字的那份。
            reason = "同步冲突或复制产生的重复文件（文件名以空格加数字结尾），请删除"
        elif lower.endswith(".pdf"):
            reason = "公告 PDF 原件"
        elif lower == "private-denylist.txt" or (
            lower.startswith(".env.") and lower != ".env.example"
        ) or lower == ".env":
            reason = "私有配置"
        elif {"data", ".fin-workbench-data", "backups"}.intersection(path.parts):
            reason = "私有数据目录"
        else:
            if staged:
                mode = git("ls-files", "--stage", "--", name).split(b" ", 1)[0]
                if mode == b"160000":
                    continue
                size = int(git("cat-file", "-s", ":" + name))
            else:
                if not path.is_symlink() and (not path.exists() or path.is_dir()):
                    continue
                size = path.lstat().st_size
            if reason is None and size > MAX_SIZE:
                reason = "文件超过 5 MiB"
            if reason is None:
                if staged:
                    data = git("show", ":" + name)
                elif path.is_symlink():
                    data = os.fsencode(os.readlink(path))
                else:
                    data = path.read_bytes()
                if data.startswith(b"%PDF-"):
                    reason = "文件内容是 PDF"
                elif names:
                    content = data.decode("utf-8", errors="replace").casefold()
                    if any(word in content for word in names):
                        reason = "内容含私有名单词条"

        if reason:
            filename = "（路径已隐藏）" if any(word in name.casefold() for word in names) else name
            print(f"拦截 {filename}：{reason}", file=sys.stderr)
            errors += 1
    return int(bool(errors))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--staged", action="store_true", help="检查 Git 暂存区")
    parser.add_argument("--denylist", type=Path, default=DEFAULT_DENYLIST, help="私有名单路径")
    sys.exit(review(**vars(parser.parse_args())))
