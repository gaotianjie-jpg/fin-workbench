#!/bin/sh
# 把评测前后对比表贴到合并请求的评论里。表里只有数字，没有公告原文。
#   scripts/post_eval_compare.sh <合并请求号> [对比表文件]
# 对比表由 make eval-compare BASE=v1 NEW=v2 生成，缺省取报告目录里最新的一张。
# 需要 gh 已登录。贴评论是对外动作，由主控执行。
set -eu
pr="${1:?用法：scripts/post_eval_compare.sh <合并请求号> [对比表文件]}"
reports="${FW_REPORTS_DIR:-$HOME/.fin-workbench-data/reports/02-evals}"
file="${2:-$(ls -t "$reports"/eval-compare-*.md 2>/dev/null | head -1)}"
if [ -z "$file" ] || [ ! -s "$file" ]; then
    echo "找不到对比表。先跑 make eval-compare BASE=<改之前的版本> NEW=<改之后的版本>。" >&2
    exit 1
fi
echo "把 $file 贴到合并请求 #$pr："
sed -n '1,12p' "$file"
gh pr comment "$pr" --body-file "$file"
