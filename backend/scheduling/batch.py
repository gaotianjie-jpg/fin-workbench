"""第 10 课课前批处理、靶子装载和同日重跑核对。"""

import argparse
import json
from datetime import date

from . import steps


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("setup", "prepare", "idempotency"))
    parser.add_argument("--day", type=date.fromisoformat, default=steps.DEFAULT_DAY)
    parser.add_argument("--mode", choices=("archive", "live"), default="archive")
    parser.add_argument("--slot", choices=("08:00", "21:00"), default="08:00")
    args = parser.parse_args()
    if args.action == "idempotency":
        result = steps.idempotency(args.day, mode=args.mode, slot=args.slot)
    elif args.action == "prepare":
        result = steps.prepare(args.day)
    else:
        result = steps.setup(args.day)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
