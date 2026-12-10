"""启动时自动发现各领域包的接口：backend/<领域>/api.py 里导出的 router。"""

import importlib
from pathlib import Path

from fastapi import APIRouter

BACKEND = Path(__file__).resolve().parents[1]


def discover(package_dir=BACKEND, package="backend"):
    """按包名排序返回 (包名, router)。api.py 导入失败直接报错，免得接口悄悄缺席。"""
    found = []
    for path in sorted(package_dir.glob("*/api.py")):
        module = importlib.import_module(f"{package}.{path.parent.name}.api")
        router = getattr(module, "router", None)
        if isinstance(router, APIRouter):
            found.append((path.parent.name, router))
    return found


def include_all(app):
    names = []
    for name, router in discover():
        app.include_router(router)
        names.append(name)
    return names
