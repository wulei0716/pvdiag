#!/bin/bash
# 用**实时真实数据**重建公网静态快照并推送到 gh-pages（由 launchd 定时触发）。
# 注意：快照公网可见、且包含真实电站名/编号。若要重新脱敏，去掉 --real-data。
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
[ -f "$HOME/.pvdiag/secrets.env" ] && set -a && . "$HOME/.pvdiag/secrets.env" && set +a

OUT="$(mktemp -d)"
CACHE="$ROOT/.deploy-gh-pages"
LOCK="$ROOT/data/.demo-sync.lock"
cleanup() { rm -rf "$OUT"; rmdir "$LOCK" 2>/dev/null || true; }
# 互斥：launchd 定时与手动同步撞在一起时，后到的直接退出（避免同一份 gh-pages 两个进程互相覆盖）
if ! mkdir "$LOCK" 2>/dev/null; then
  echo "[$(date '+%F %T')] 已有同步在进行，跳过本次"
  rm -rf "$OUT"
  exit 0
fi
on_error() {
  code=$?
  "$ROOT/.venv/bin/python" -c "import json,sys; from datetime import datetime; json.dump({'at': datetime.now().astimezone().isoformat(timespec='seconds'), 'code': int(sys.argv[1])}, open(sys.argv[2], 'w'))" \
    "$code" "$ROOT/data/logs/demo.last_error" 2>/dev/null || true
  cleanup
  exit "$code"
}
trap cleanup EXIT
trap on_error ERR

./.venv/bin/pvdiag export-site --out "$OUT" --real-data

if [ ! -d "$CACHE/.git" ]; then
  rm -rf "$CACHE"
  git clone --branch gh-pages --depth 1 "https://github.com/wulei0716/pvdiag.git" "$CACHE"
  git -C "$CACHE" config user.email deploy@local
  git -C "$CACHE" config user.name pvdiag-demo
fi
find "$CACHE" -maxdepth 1 -name '*.html' -delete
rm -f "$CACHE/.nojekyll"
cp -R "$OUT"/. "$CACHE"/
cd "$CACHE"
git add -A
if git diff --cached --quiet; then
  echo "[$(date '+%F %T')] 无变化，跳过推送"
  exit 0
fi
# 只保留一个"快照提交"：每次 amend 上一次，再 force-with-lease 推送。
# 否则每 30 分钟一个提交，几天就把 .git 撑大到几百 MB。
if git log -1 --format=%s | grep -q '^site: 实时数据快照'; then
  git commit -q --amend -m "site: 实时数据快照 $(date '+%Y-%m-%d %H:%M')"
else
  git commit -q -m "site: 实时数据快照 $(date '+%Y-%m-%d %H:%M')"
fi
PAGES=$(find "$OUT" -maxdepth 1 -name '*.html' | wc -l | tr -d ' ')
REMOTE="https://github.com/wulei0716/pvdiag.git"
if [ -n "${PVDIAG_GH_TOKEN:-}" ]; then
  REMOTE="https://x-access-token:${PVDIAG_GH_TOKEN}@github.com/wulei0716/pvdiag.git"
fi
# gh-pages 只由本脚本生成，直接 force 推送（避免 lease 检查在 amend 后报错刷日志）
git -c http.version=HTTP/1.1 push -q --force "$REMOTE" gh-pages
COMMIT=$(git rev-parse --short HEAD)
# 成功标记：给 doctor/ops 判断"最后一次成功推送"，而不是只看日志有没有被写过
"$ROOT/.venv/bin/python" -c "import json,sys; from pvdiag.clock import now; json.dump({'at': now().astimezone().isoformat(timespec='seconds'), 'commit': sys.argv[1], 'pages': int(sys.argv[2])}, open(sys.argv[3], 'w'))" \
  "$COMMIT" "$PAGES" "$ROOT/data/logs/demo.last_ok"
rm -f "$ROOT/data/logs/demo.last_error"
echo "[$(date '+%F %T')] 已推送 ${COMMIT}（${PAGES} 页）"
