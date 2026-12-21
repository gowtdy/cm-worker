#!/usr/bin/env bash
# 读取 update_file.txt 中的相对路径列表，将对应文件从 /app 拷贝到 build_assets，保留相对路径与属性。
set -euo pipefail

SRC_ROOT="${SRC_ROOT:-/app}"
DEST_ROOT="${DEST_ROOT:-/workspace/videocreate-worker/build_assets}"
UPDATE_LIST="${UPDATE_LIST:-$SRC_ROOT/stat/update_file.txt}"

if [[ ! -d "$SRC_ROOT" ]]; then
  echo "error: source root not found: $SRC_ROOT" >&2
  exit 1
fi

if [[ ! -f "$UPDATE_LIST" ]]; then
  echo "error: update list not found: $UPDATE_LIST" >&2
  exit 1
fi

mkdir -p "$DEST_ROOT"

copied=0
skipped=0

while IFS= read -r relpath || [[ -n "$relpath" ]]; do
  # 跳过空行与注释
  [[ -z "${relpath//[[:space:]]/}" ]] && continue
  [[ "$relpath" =~ ^[[:space:]]*# ]] && continue

  # 去掉首尾空白
  relpath="${relpath#"${relpath%%[![:space:]]*}"}"
  relpath="${relpath%"${relpath##*[![:space:]]}"}"

  # 去掉前导 ./ 或 /
  relpath="${relpath#./}"
  relpath="${relpath#/}"

  src="$SRC_ROOT/$relpath"
  dest="$DEST_ROOT/$relpath"

  if [[ ! -e "$src" ]]; then
    echo "warning: skip missing file: $src" >&2
    skipped=$((skipped + 1))
    continue
  fi

  mkdir -p "$(dirname "$dest")"
  echo "copying $src -> $dest"
  # -a: 保留模式/属主/时间戳/软链等属性
  cp -a "$src" "$dest"
  copied=$((copied + 1))
done < "$UPDATE_LIST"

echo "done: synced $copied file(s) to $DEST_ROOT (skipped $skipped)"
