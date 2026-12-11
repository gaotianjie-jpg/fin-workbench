"""第 10 课一次性数据库快照和删库恢复演练。只允许删除本工具创建的演练库。"""

import argparse
import gzip
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID, uuid4

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from psycopg.rows import dict_row

from backend.common import effects

ACTIONS = ("backup", "restore-drill", "backup-clean")
IMAGE = "pgvector/pgvector:0.8.7-pg18"
DEV_DIR = Path.home() / ".fin-workbench-data/reports/05/backup"
MOUNT = Path("/Volumes/Lexar")
FORMAL_DIR = MOUNT / "fin-workbench-data/backup"
MANIFEST = "lesson10.json"


class DrillError(RuntimeError):
    """可以原样显示给学员的错误。"""


def _settings():
    app = conninfo_to_dict(os.environ.get("DATABASE_URL", "")) if os.getenv("DATABASE_URL") else {}
    source = os.getenv("FW_BACKUP_DATABASE_URL")
    if not source and (app.get("host"), app.get("port"), app.get("dbname")) == (
        "127.0.0.1", "5505", "workbench"
    ):
        source = make_conninfo(host="127.0.0.1", port=5505, user="fw_owner", dbname="workbench")
    if not source:
        raise DrillError("请在宿主机配置 FW_BACKUP_DATABASE_URL，指定工作台库的建表账号连接。")
    opts = conninfo_to_dict(source)
    if opts.get("dbname") != "workbench":
        raise DrillError("备份来源必须是 workbench。")
    dev = (opts.get("host"), opts.get("port")) == ("127.0.0.1", "5505")
    if not dev and not MOUNT.is_mount():
        raise DrillError("请插上 Lexar 外置盘，再做备份演练。")
    base = DEV_DIR if dev else FORMAL_DIR
    if not dev and not base.resolve().is_relative_to(MOUNT):
        raise DrillError("备份目录已被重定向，请检查 Lexar 外置盘。")
    return source, base / "lesson-10"


def _save(path, data, *, mode=0o600):
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as temp:
        json.dump(data, temp, ensure_ascii=False)
        os.fchmod(temp.fileno(), mode)
        temp.flush()
        os.fsync(temp.fileno())
    os.replace(temp.name, path)


def _pgtool(source, database, tool, args, stream):
    # 凭证只经过环境；文件流在宿主机打开，临时客户端无需挂载宿主机目录。
    params = conninfo_to_dict(source)
    params.pop("dbname", None)
    env = os.environ.copy()
    variables = {"PGDATABASE": database}
    for name, value in params.items():
        if name not in {"user", "password", "host", "port", "connect_timeout", "sslmode"}:
            raise DrillError(f"备份连接暂不支持参数 {name}。")
        variables["PG" + name.upper()] = value
    if "PGPASSWORD" not in variables and env.get("PGPASSWORD"):
        variables["PGPASSWORD"] = env["PGPASSWORD"]
    binary = shutil.which(tool)
    if binary:
        command = [binary]
    else:
        if not shutil.which("docker"):
            raise DrillError("找不到 PostgreSQL 客户端；请在宿主机启动备份演练服务。")
        if variables.get("PGHOST") in ("localhost", "127.0.0.1"):
            variables["PGHOST"] = "host.docker.internal"
        command = ["docker", "run", "--rm", "-i", "--pull=never", "--name",
                   "fwdev-05-pgtools-" + uuid4().hex[:12]]
        for key in variables:
            command.extend(["-e", key])
        command.extend([IMAGE, tool])
    env.update(variables)
    streams = {"stdout": stream} if tool == "pg_dump" else {"stdin": stream}
    response = subprocess.run(command + args, env=env, check=False, stderr=subprocess.PIPE, **streams)
    if response.returncode:
        # 不回显可能带源数据、连接字符串或地址的错误行。
        raise DrillError(f"{tool} 失败（退出码 {response.returncode}），请检查客户端主版本、连接权限及磁盘空间。")


@contextmanager
def _snapshot(source, database):
    with psycopg.connect(source, dbname=database, row_factory=dict_row) as conn:
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        conn.execute("SET LOCAL timezone = 'UTC'")
        conn.execute("SET LOCAL DateStyle = 'ISO, YMD'")
        conn.execute("SET LOCAL extra_float_digits = 3")
        conn.execute("SET LOCAL bytea_output = 'hex'")
        conn.execute("SET LOCAL IntervalStyle = 'postgres'")
        yield conn


def _tables(conn):
    return conn.execute(
        """SELECT n.nspname AS schema, c.relname AS name FROM pg_class c
           JOIN pg_namespace n ON n.oid=c.relnamespace
           WHERE c.relkind IN ('r','p') AND NOT c.relispartition
             AND n.nspname NOT LIKE 'pg\\_%' AND n.nspname <> 'information_schema'
           ORDER BY 1,2"""
    ).fetchall()


def _sequences(conn):
    return conn.execute("""
        SELECT schemaname, sequencename FROM pg_sequences
        WHERE left(schemaname, 3) <> 'pg_' AND schemaname <> 'information_schema'
        ORDER BY schemaname, sequencename
    """).fetchall()


def _row_hashes(conn, table):
    # 每行保存 32 字节校验码，按字节序排列并保留重复次数，可核出等行数的错行。
    statement = sql.SQL(
        "SELECT sha256(convert_to(to_jsonb(t)::text,'UTF8')) AS h FROM {} AS t ORDER BY h"
    ).format(sql.Identifier(table["schema"], table["name"]))
    with conn.cursor(name="lesson10_hashes") as cur:
        cur.execute(statement)
        for row in cur:
            yield bytes(row["h"])


def _hash_file(index):
    return f"table-{index}.sha256.gz"


def _dump_snapshot(source, root, state):
    started = time.monotonic()
    tables = {}
    with _snapshot(source, "workbench") as conn:
        snapshot = conn.execute("SELECT pg_export_snapshot() AS id").fetchone()["id"]
        sequence_names = [f"{s['schemaname']}.{s['sequencename']}" for s in _sequences(conn)]
        for index, table in enumerate(_tables(conn)):
            digest, count = hashlib.sha256(), 0
            with gzip.open(root / _hash_file(index), "wb", compresslevel=1) as out:
                for row in _row_hashes(conn, table):
                    out.write(row)
                    digest.update(row)
                    count += 1
            tables[table["schema"] + "." + table["name"]] = {
                "count": count, "sha256": digest.hexdigest(), "index": index
            }
        with (root / "workbench.dump").open("wb") as out:
            _pgtool(source, "workbench", "pg_dump", ["-Fc", "--snapshot", snapshot], out)
    size = (root / "workbench.dump").stat().st_size
    state.update(tables=tables, sequence_names=sequence_names, bytes=size,
                 backup_seconds=round(time.monotonic() - started, 3), complete=True)
    _save(root / MANIFEST, state)


def _chunks(src):
    while chunk := src.read(32):
        if len(chunk) != 32:
            raise DrillError("备份的行校验清单已损坏。")
        yield chunk


def _compare(expected: Iterator[bytes], actual: Iterator[bytes]):
    a, b = next(expected, None), next(actual, None)
    left, right = hashlib.sha256(), hashlib.sha256()
    before = after = missing = extra = 0
    while a is not None or b is not None:
        take_a = a is not None and (b is None or a <= b)
        take_b = b is not None and (a is None or b <= a)
        if take_a:
            before += 1
            left.update(a)
            missing += int(not take_b)
            a = next(expected, None)
        if take_b:
            after += 1
            right.update(b)
            extra += int(not take_a)
            b = next(actual, None)
    return {"before": before, "after": after, "sha256_before": left.hexdigest(),
            "sha256_after": right.hexdigest(), "lost_rows": missing, "extra_rows": extra,
            "identical": missing == extra == 0}


def _verify(source, database, root, state):
    result = {}
    with _snapshot(source, database) as conn:
        present = {t["schema"] + "." + t["name"]: t for t in _tables(conn)}
        for name in sorted(present.keys() | state["tables"].keys()):
            expected = state["tables"].get(name)
            actual = _row_hashes(conn, present[name]) if name in present else iter(())
            if expected:
                with gzip.open(root / _hash_file(expected["index"]), "rb") as src:
                    row = _compare(_chunks(src), actual)
                if (row["before"], row["sha256_before"]) != (expected["count"], expected["sha256"]):
                    raise DrillError("源快照的校验清单已损坏。")
            else:
                row = _compare(iter(()), actual)
            row["identical"] = row["identical"] and bool(expected) and name in present
            result[name] = row
    return result


def _database(state):
    # 库名只从工具生成的 UUID 派生，不接受请求参数或任意 manifest 字符作为库名。
    return "fw_lesson10_drill_" + UUID(state["backup_id"]).hex


def _drop_drill(admin, state):
    name = _database(state)
    row = admin.execute(
        """SELECT oid,shobj_description(oid,'pg_database') AS tag FROM pg_database
           WHERE datname=%s""", (name,),
    ).fetchone()
    if not row:
        return
    if row["tag"] != "fw-lesson-10:" + state["backup_id"] or row["oid"] != state.get("drill_oid"):
        raise DrillError("同名数据库没有匹配的演练标记，已保留，请检查。")
    admin.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(name)))


def _restore_once(admin, source, root, state):
    name = _database(state)
    ident = sql.Identifier(name)
    admin.execute(sql.SQL("CREATE DATABASE {} TEMPLATE template0").format(ident))
    # 若创建与打标之间异常，后续只报告同名冲突，不会删掉缺少标记的库。
    admin.execute(sql.SQL("REVOKE CONNECT ON DATABASE {} FROM PUBLIC").format(ident))
    admin.execute(sql.SQL("COMMENT ON DATABASE {} IS {}").format(
        ident, sql.Literal("fw-lesson-10:" + state["backup_id"])
    ))
    state["drill_oid"] = admin.execute(
        "SELECT oid FROM pg_database WHERE datname=%s", (name,)
    ).fetchone()["oid"]
    _save(root / MANIFEST, state)
    with (root / "workbench.dump").open("rb") as src:
        _pgtool(source, name, "pg_restore", ["--exit-on-error", "--single-transaction", "-d", name], src)


def _sequence_states(source, database):
    # PostgreSQL 的序列可在事务快照外推进。比较同一归档的两次恢复，无需暂停来源库取号。
    with _snapshot(source, database) as conn:
        states = {}
        for sequence in _sequences(conn):
            schema, name = sequence["schemaname"], sequence["sequencename"]
            query = sql.SQL("SELECT last_value, is_called FROM {}").format(sql.Identifier(schema, name))
            states[f"{schema}.{name}"] = conn.execute(query).fetchone()
        return states


def _drill(admin, source, root, state):
    if not state.get("complete"):
        raise DrillError("备份尚未完成，请先点备份。")
    _drop_drill(admin, state)
    started = time.monotonic()
    _restore_once(admin, source, root, state)
    database = _database(state)
    first_sequences = _sequence_states(source, database)
    first = time.monotonic() - started
    started = time.monotonic()
    _drop_drill(admin, state)
    _restore_once(admin, source, root, state)
    tables = _verify(source, database, root, state)
    second_sequences = _sequence_states(source, database)
    # 较早的备份清单只有表名，仍可用首次恢复的序列目录执行同一次删除重建演练。
    expected_sequences = set(state.get("sequence_names", first_sequences))
    sequence_names = expected_sequences | first_sequences.keys() | second_sequences.keys()
    sequence_mismatches = sorted(name for name in sequence_names
                                 if name not in expected_sequences or name not in first_sequences
                                 or first_sequences[name] != second_sequences.get(name))
    duration = round(time.monotonic() - started, 3)
    lost = sum(t["lost_rows"] for t in tables.values())
    extra = sum(t["extra_rows"] for t in tables.values())
    tables_match = all(t["identical"] for t in tables.values())
    with admin.transaction():
        admin.execute("SET LOCAL ROLE fw_app")
        for metric, value, unit in (("恢复用时", duration, "秒"), ("恢复丢失行数", lost, "条")):
            effects.record("scheduling", metric, value, unit=unit, lesson=10, version=state["backup_id"],
                           sample_size=len(tables), conn=admin,
                           note=f"截至备份快照；含重建和内容核对。新增或变更行 {extra}，全部表一致："
                                f"{'是' if tables_match else '否'}。两次恢复有差异的序列 {len(sequence_mismatches)} 个。")
    return {"tables": tables, "restore_seconds": duration, "first_restore_seconds": round(first, 3),
            "lost_rows": lost, "extra_rows": extra, "identical": tables_match and not sequence_mismatches,
            "sequences_checked": len(sequence_names), "sequence_mismatches": sequence_mismatches,
            "bytes": state["bytes"]}


def _clean(admin, root, state):
    owned = {MANIFEST, "workbench.dump"} | {
        _hash_file(t["index"]) for t in state.get("tables", {}).values()
    }
    entries = list(root.iterdir())
    # 写到一半的清单只接受本工具固定的文件名。
    if any(p.is_symlink() or not p.is_file() or (
        p.name not in owned and (state.get("complete") or not re.fullmatch(r"table-\d+\.sha256\.gz", p.name))
    ) for p in entries):
        raise DrillError("演练目录含其他文件，已保留目录和演练库。")
    _drop_drill(admin, state)
    for p in entries:
        if p.name != MANIFEST:
            p.unlink()
    (root / MANIFEST).unlink()
    root.rmdir()
    return {"cleaned": True, "cleaned_at": datetime.now(UTC).isoformat()}


def _execute(action):
    source, root = _settings()
    with psycopg.connect(source, row_factory=dict_row, autocommit=True) as admin:
        if not admin.execute("SELECT pg_try_advisory_lock(1050010) AS locked").fetchone()["locked"]:
            raise DrillError("另一次备份或演练正在进行。")
        origin = admin.execute(
            """SELECT system_identifier::text AS cluster, oid AS database
               FROM pg_control_system(), pg_database WHERE datname=current_database()"""
        ).fetchone()
        if root.is_symlink():
            raise DrillError("演练目录是符号链接，已停止。")
        if not root.exists():
            if action == "backup-clean":
                return {"action": action, "backup_id": None, "cleaned": True,
                        "cleaned_at": datetime.now(UTC).isoformat()}
            if action != "backup":
                raise DrillError("请先做一次备份。")
            root.mkdir(mode=0o700, parents=True)
            state = {"format": "fw-lesson-10-v1", "backup_id": str(uuid4()), "origin": origin}
            _save(root / MANIFEST, state)
        else:
            path = root / MANIFEST
            if path.is_symlink() or not path.is_file():
                raise DrillError("现有目录没有第 10 课标记，已保留。")
            state = json.loads(path.read_text())
            if state.get("format") != "fw-lesson-10-v1" or state.get("origin") != origin:
                raise DrillError("已有备份的数据库与当前连接不符，已保留。")
            _database(state)
            if any(p.is_symlink() for p in root.iterdir()):
                raise DrillError("演练目录含符号链接，已停止。")
        if action == "backup":
            if not state.get("complete"):
                _dump_snapshot(source, root, state)
            result = {key: state[key] for key in ("tables", "backup_seconds", "bytes")}
        elif action == "restore-drill":
            result = _drill(admin, source, root, state)
        else:
            result = _clean(admin, root, state)
        return {"action": action, "backup_id": state["backup_id"], **result}


def _submit(directory, action):
    """容器端和宿主机通过绑定目录交接请求及结果。"""
    heartbeat = directory / "worker.ready"
    if not heartbeat.exists() or time.time() - heartbeat.stat().st_mtime > 10:
        raise DrillError("请主控在宿主机启动 make lesson-10-backup-worker，或等待当前演练结束。")
    key = uuid4().hex
    request = directory / (key + ".request")
    result = directory / (key + ".result")
    _save(request, {"action": action}, mode=0o644)
    for _ in range(7200):
        if result.exists():
            try:
                message = json.loads(result.read_text())
            finally:
                result.unlink(missing_ok=True)
            if "error" in message:
                raise DrillError(message["error"])
            return message["result"]
        time.sleep(0.5)
    request.unlink(missing_ok=True)
    raise DrillError("等待演练结果超过一小时，请主控检查宿主机进程及演练库。")


def run_action(action):
    if action not in ACTIONS:
        raise DrillError("未知的备份动作。")
    if os.getenv("FW_BACKUP_SPOOL"):
        return _submit(Path(os.environ["FW_BACKUP_SPOOL"]), action)
    try:
        return _execute(action)
    except (OSError, psycopg.Error, ValueError, KeyError) as exc:
        # 原始异常可能带连接凭证或原文；对普通接口只返回发生错误的类型。
        raise DrillError(f"演练中止（{type(exc).__name__}），请核对数据库权限、备份文件与可用空间。") from None


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=ACTIONS)
    try:
        print(json.dumps(run_action(parser.parse_args().action), ensure_ascii=False, indent=2))
    except DrillError as exc:
        print(exc, file=sys.stderr)
        sys.exit(1)
