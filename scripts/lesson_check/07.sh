#!/bin/sh
set -eu
web="${WEB:-http://127.0.0.1:3103}"
api="${API:-http://127.0.0.1:8103}"
for target in "$api/query/ready" "$web/query" "$web/api/query/questions" "$web/lesson-cards/07"; do
    curl -fsS --max-time 15 "$target" >/dev/null || { echo "未就绪 $target；请检查服务及 prepare、setup"; exit 1; }
done
echo "第七课就绪：十份口径草稿、六个预埋错误、智能问数页和提示卡。"
