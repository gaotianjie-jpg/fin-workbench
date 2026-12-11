"""换主力模型只改配置：把网关配置里 buyback 背后的 model 一行，改成某条候选路由现在指的那一款。

只动一行，按行改、原地写回（配置文件是单个文件挂进网关容器的，换成新文件容器里看不到）。
不解析整份 YAML：这份配置的写法固定，每条路由是
    - model_name: 名字
      litellm_params:
        model: 厂商/型号
改完由调用方让网关重新读配置（重启网关容器），再重跑基线。程序一行不用改。
"""

import re
from pathlib import Path

MAIN = "buyback"
NAME = re.compile(r"^\s*-\s*model_name:\s*(?P<name>[^\s#]+)\s*(#.*)?$")
MODEL = re.compile(r"^(?P<head>\s+model:\s*)(?P<model>[^\s#]+)(?P<tail>\s*(#.*)?)$")
PARAMS = re.compile(r"^\s+litellm_params:\s*(?P<rest>.*)$")


class SwitchError(ValueError):
    """换不了，原因写在消息里。"""


def routes(text):
    """读出每条路由的型号和 model 那一行的行号：{路由名: (型号, 行号)}。"""
    found, current = {}, None
    for number, line in enumerate(text.split("\n")):
        name = NAME.match(line)
        if name:
            current = name["name"]
            continue
        if line and not line[0].isspace():
            current = None  # 出了 model_list
        params = PARAMS.match(line)
        if current and params and params["rest"].lstrip().startswith(("&", "*")):
            found[current] = (None, number)  # 用了锚点或引用，和别的路由共用设置
            continue
        model = MODEL.match(line)
        if current and model and current not in found:
            found[current] = (model["model"], number)
    return found


def switch(text, route, *, main=MAIN):
    """返回（改好的文本，原来的型号，新的型号）。已经是那一款时文本原样返回。"""
    found = routes(text)
    if route == main:
        raise SwitchError(f"ROUTE 要给候选路由的名字（如 qwen-flash、deepseek-pro），不是 {main} 自己")
    if main not in found:
        raise SwitchError(f"配置里没有 {main} 这条路由")
    if route not in found:
        names = "、".join(name for name in found if name != main)
        raise SwitchError(f"配置里没有 {route} 这条路由。可选：{names}")
    for name in (main, route):
        if found[name][0] is None:
            raise SwitchError(f"{name} 和别的路由共用同一段设置（YAML 锚点），先把它拆成各写各的再换")
    old, line_number = found[main]
    new = found[route][0]
    if old == new:
        return text, old, new
    lines = text.split("\n")
    match = MODEL.match(lines[line_number])
    lines[line_number] = f"{match['head']}{new}{match['tail']}"
    return "\n".join(lines), old, new


def switch_file(path, route, *, main=MAIN, dry_run=False):
    """改配置文件，返回 {old, new, changed, line}。原地写回，不换文件。"""
    path = Path(path)
    text = path.read_text(encoding="utf-8")
    changed, old, new = switch(text, route, main=main)
    line = routes(text)[main][1] + 1
    if changed != text and not dry_run:
        with path.open("r+", encoding="utf-8") as handle:
            handle.seek(0)
            handle.write(changed)
            handle.truncate()
    return {"old": old, "new": new, "changed": changed != text, "line": line, "path": str(path)}
