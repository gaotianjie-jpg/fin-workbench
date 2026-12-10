"""课前真调一次模型，确认整条路是通的：建一组实验、逐次跑、报数。只用标准库。

    python3 scripts/lesson_smoke.py --api http://127.0.0.1:8000 --prompt-version ref --runs 1
    python3 scripts/lesson_smoke.py --kind spot --runs 3 --prompt-version v1     # 第 2 课：抽查 3 份
"""

import argparse
import json
import sys
import urllib.error
import urllib.request


def call(api, path, body=None, timeout=200):
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(api + path, data=data, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.load(response)
    except urllib.error.HTTPError as error:
        detail = error.read().decode("utf-8", "replace")
        try:
            detail = json.loads(detail).get("detail", detail)
        except ValueError:
            pass
        sys.exit(f"失败：{path} 返回 {error.code}：{detail}")
    except OSError as error:
        sys.exit(f"失败：连不上 {api}（{error}）")


def main():
    parser = argparse.ArgumentParser(description="课前真调模型的冒烟检查")
    parser.add_argument("--api", default="http://127.0.0.1:8000")
    parser.add_argument("--kind", default="repeat", choices=("repeat", "spot"))
    parser.add_argument("--runs", type=int, default=1)
    parser.add_argument("--prompt-version", default="ref")
    parser.add_argument("--route", default="buyback")
    parser.add_argument("--announcement", help="指定公告编号；不给就随机挑一份")
    options = parser.parse_args()

    body = {"kind": options.kind, "n": options.runs, "prompt_version": options.prompt_version,
            "route": options.route, "thinking": False, "stream": True}
    if options.kind == "repeat":
        picked = options.announcement or call(options.api, "/lab/random-announcement")["announcement_id"]
        body["announcement_id"] = picked
    batch = call(options.api, "/lab/batches", body)
    print(f"{'连跑' if options.kind == 'repeat' else '抽查'} {batch['params']['n']} 次，"
          f"提示词 {options.prompt_version}，路由 {options.route}")
    failed = 0
    for seq in range(1, batch["params"]["n"] + 1):
        run = call(options.api, f"/lab/batches/{batch['id']}/runs", {"seq": seq})
        if run["status"] != "ok":
            failed += 1
            print(f"  第 {seq} 次 失败：{run['http_status'] or ''} {run['status']} {run['error']}")
            continue
        print(f"  第 {seq} 次 {run['announcement_id']} 状态码 {run['http_status']} 输入 {run['input_tokens']} "
              f"输出 {run['output_tokens']} token 首字 {run['ttft_ms']} 毫秒 共 {run['total_ms']} 毫秒 "
              f"${run['cost_usd']} 核对{'通过' if run['verified'] else '不通过'}")
    if failed:
        sys.exit(f"{failed} 次调用失败，先排查再上课。")
    print("整条路是通的。")


if __name__ == "__main__":
    main()
