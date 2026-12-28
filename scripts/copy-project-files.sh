#!/usr/bin/env bash
set -euo pipefail

if [[ $# -ne 1 ]]; then
    echo "사용법: $0 /path/to/project" >&2
    exit 2
fi

source_root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
target="$1"

if [[ ! -d "$target" ]]; then
    echo "대상 디렉터리가 존재하지 않습니다: $target" >&2
    exit 1
fi

target="$(cd -- "$target" && pwd)"
if [[ "$target" == "$source_root" ]]; then
    echo '복사 원본과 같은 디렉터리는 지정할 수 없습니다.' >&2
    exit 1
fi
mkdir -p \
    "$target/docs/design" \
    "$target/docs/plans/archive" \
    "$target/docs/requirements/archive"

cp "$source_root/docs/PLANS.md" "$target/docs/PLANS.md"
printf '# 후속 아이디어\n' > "$target/docs/FUTURE_IDEAS.md"
templates="$source_root/.agents/skills/product-design/templates"
for name in PRODUCT ARCHITECTURE; do
    template="$target/docs/$name.template.md"
    if [[ ! -f "$template" ]]; then
        template="$templates/$name.template.md"
    fi
    cp "$template" "$target/docs/$name.md"
done

echo "Loop Manager 프로젝트 파일을 복사했습니다: $target"
