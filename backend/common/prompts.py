"""取提示词的统一入口：库里有就用库里的（学员在网页上写的），没有再读仓库里的文件。

文件放在 prompts/<名称>/<版本>.md；库里是 prompt_versions 表，只增，改了就存成新版本。
"""

import os
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import psycopg

from . import db

NAME = re.compile(r"[a-z][a-z0-9_]*")
VERSION = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,39}")
NUMBERED = re.compile(r"v([0-9]+)")
PLACEHOLDER = "【占位】"
LESSON_TWO = ("buyback_extract", "v1")


class PromptUnavailable(Exception):
    """取不到提示词。status_code 是建议回给网页的 HTTP 状态。"""

    def __init__(self, status_code, detail):
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


@dataclass(frozen=True)
class Prompt:
    name: str
    version: str
    body: str
    source: str  # db 或 file
    note: str | None = None
    role_code: str | None = None
    created_at: datetime | None = None


def prompt_root():
    return Path(os.getenv("PROMPTS_DIR") or Path(__file__).resolve().parents[2] / "prompts")


def _check(name, version=None):
    if not isinstance(name, str) or not NAME.fullmatch(name):
        raise PromptUnavailable(400, "提示词名称只能用小写字母、数字和下划线")
    if version is not None and (not isinstance(version, str) or not VERSION.fullmatch(version)):
        raise PromptUnavailable(400, "提示词版本名只能用字母、数字、点、横线和下划线")


def _file_body(name, version):
    """文件里的正文；没有这个文件返回 None，还是占位返回空串。"""
    try:
        content = (prompt_root() / name / f"{version}.md").read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        return None
    return "" if content.startswith(PLACEHOLDER) else content


def _run(conn, query, values, *, one=False):
    def execute(c):
        cursor = c.execute(query, values)
        return cursor.fetchone() if one else cursor.fetchall()

    if conn is not None:
        return execute(conn)
    with db.connect() as own:
        return execute(own)


def get(name, version, *, conn=None) -> Prompt:
    """取一个版本的提示词正文。

    库和文件里都没有这个版本报 404；只有占位文件、还没人写报 409。
    """
    _check(name, version)
    row = _run(conn, """
        SELECT name, version, body, note, role_code, created_at FROM prompt_versions
        WHERE name = %s AND version = %s
    """, (name, version), one=True)
    if row:
        return Prompt(source="db", **row)
    body = _file_body(name, version)
    if not body and (name, version) == LESSON_TWO:
        # 学员第 2 课要亲手写的那一版：库里没有时，文件不在、是空的、是占位，都是"还没写"。
        raise PromptUnavailable(409, "请先完成第 2 课的回购抽取提示词")
    if body is None:
        raise PromptUnavailable(404, f"找不到提示词 {name} 的版本 {version}")
    if not body:
        raise PromptUnavailable(409, f"提示词 {name} 的版本 {version} 还没写，请先在网页上写好并保存")
    return Prompt(name, version, body, "file")


def versions(name, *, conn=None):
    """列出一个名称下的全部版本，新的在前。库里的排在文件前面；占位文件标 placeholder。"""
    _check(name)
    rows = _run(conn, """
        SELECT version, note, role_code, created_at, length(body) AS length FROM prompt_versions
        WHERE name = %s ORDER BY id DESC
    """, (name,))
    items = [{**row, "source": "db", "placeholder": False} for row in rows]
    saved = {row["version"] for row in rows}
    folder = prompt_root() / name
    for path in sorted(folder.glob("*.md"), reverse=True) if folder.is_dir() else ():
        if path.stem in saved or not VERSION.fullmatch(path.stem):
            continue
        body = _file_body(name, path.stem)
        items.append({"version": path.stem, "note": None, "role_code": None, "created_at": None,
                      "length": len(body), "source": "file", "placeholder": not body})
    return items


def save(name, body, *, version=None, note=None, role="research", conn=None) -> Prompt:
    """把正文存成一个新版本。不给版本号就顺着 v1、v2 往下排；同名同版本已存在报 409。"""
    _check(name, version)
    if not isinstance(body, str) or not body.strip() or body.strip().startswith(PLACEHOLDER):
        raise PromptUnavailable(422, "提示词正文不能为空")

    def write(c):
        label = version
        if label is None:
            taken = c.execute("SELECT version FROM prompt_versions WHERE name = %s", (name,))
            numbers = [int(m.group(1)) for row in taken if (m := NUMBERED.fullmatch(row["version"]))]
            label = f"v{max(numbers, default=0) + 1}"
        try:
            with c.transaction():
                row = c.execute("""
                    INSERT INTO prompt_versions (name, version, body, note, role_code)
                    VALUES (%s, %s, %s, %s, %s)
                    RETURNING name, version, body, note, role_code, created_at
                """, (name, label, body, note, role)).fetchone()
        except psycopg.errors.UniqueViolation:
            raise PromptUnavailable(409, f"{name} 的版本 {label} 已经存在，请换一个版本号") from None
        return Prompt(source="db", **row)

    if conn is not None:
        return write(conn)
    with db.connect() as own:
        return write(own)
