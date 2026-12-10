"""评测的命令行入口，Makefile 里的目标都调它。python -m backend.evals <子命令> --help 看参数。"""

import argparse
import sys

from . import cli


def main():
    parser = argparse.ArgumentParser(prog="python -m backend.evals", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for register in cli.COMMANDS:
        register(commands)
    options = parser.parse_args()
    sys.exit(options.handler(options) or 0)


if __name__ == "__main__":
    main()
