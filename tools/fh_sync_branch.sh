#!/usr/bin/env bash
# main(또는 지정 커밋) 코드를 fadehost 배포 브랜치로 복사. push 1번 = FadeHost 배포 1번
#
#   tools/fh_sync_branch.sh [소스커밋, 기본 origin/main] [--dry]
#
# DB, 상태판 산출물은 안 넘김. FadeHost 쪽은 /data/storage 에 따로 있음
# 코드 차이 없으면 커밋/푸시 안 함 (무료 배포 횟수 아끼려고)
set -euo pipefail

SRC_REF=${1:-origin/main}
DRY=${2:-}
EXCLUDE=(botstate.sqlite3 docs/status.json docs/history.jsonl docs/prefilter_audit.jsonl docs/handoff.json)

git fetch -q origin main fadehost
SRC=$(git rev-parse "${SRC_REF}^{commit}")
PARENT=$(git rev-parse origin/fadehost)

TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT
export GIT_INDEX_FILE="$TMP/index"
git read-tree "$SRC"
git rm -q --cached --ignore-unmatch "${EXCLUDE[@]}" >/dev/null
TREE=$(git write-tree)
unset GIT_INDEX_FILE

if [[ "$TREE" == "$(git rev-parse "${PARENT}^{tree}")" ]]; then
  echo "fadehost 와 코드 같음 ($(git rev-parse --short "$SRC")). 배포 안 함"
  exit 0
fi

echo "바뀌는 파일:"
git diff --stat "$PARENT" "$TREE" | tail -20

if [[ "$DRY" == "--dry" ]]; then
  echo "--dry 라 커밋 안 함"
  exit 0
fi

MSG="Sync from main $(git rev-parse --short "$SRC") [skip ci]"
NEW=$(git commit-tree "$TREE" -p "$PARENT" -m "$MSG")
git push -q origin "$NEW:refs/heads/fadehost"
echo "fadehost <- $(git rev-parse --short "$NEW") ($MSG)"
