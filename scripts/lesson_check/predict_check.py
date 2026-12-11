"""检查课上将要读取的数据。重复检查不会开封、登记或调用模型。"""

import json
import os
import sys
from urllib.request import urlopen


def read(url, *, document=False):
    with urlopen(url, timeout=30) as response:
        return response.read().decode() if document else json.load(response)


def check(lesson, api, web):
    page = "predict" if lesson == "11" else "backtest"
    read(f"{web}/lesson-cards/{lesson}")
    html = read(f"{web}/ledger/{page}", document=True)
    if "error-note" in html and 'role="alert"' in html:
        raise ValueError("页面显示取数错误，请检查后端")
    view = read(f"{web}/api/predict/" + ("ledger" if lesson == "11" else "backtest"))
    tests = {"网页、提示卡与后端转发": True}
    if lesson == "11":
        tests.update(
            {
                "三个期限有历史回放成绩": {r["horizon"] for r in view["replay"] if r["n"]}
                == {1, 5, 20},
                "正式校验链完整": read(f"{api}/predict/verify")["ok"],
                "有可复制的演练来源": bool(view["live"]["registered"] or view["replay"]),
            }
        )
    else:
        tests.update(
            {
                "三段时间齐全": bool(view["split"]),
                "封存段可在课上首次打开": not view["opening"],
                "报告已装载": bool(view["report"]),
                "有配对的真实原名和隐名成绩": view["memory"]["pairs"] > 0,
                "三路信号可以手算": len(view["weights"]["routes"]) == 3,
            }
        )
    return tests


if __name__ == "__main__":
    try:
        results = check(
            sys.argv[1],
            os.environ.get("API", "http://127.0.0.1:8106"),
            os.environ.get("WEB", "http://127.0.0.1:3106"),
        )
    except (OSError, ValueError, KeyError) as exc:
        sys.exit(f"课前检查未通过：{exc}")
    for name, ok in results.items():
        print("就绪" if ok else "缺项", name)
    sys.exit(0 if all(results.values()) else 1)
