#!/usr/bin/env bash
set -euo pipefail
umask 077
app=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
[[ $(uname -sm) == 'Linux x86_64' ]] || { echo '需要 Linux x86_64' >&2; exit 1; }
export OPENMOON_ROOT="${OPENMOON_ROOT:-${XDG_DATA_HOME:-$HOME/.local/share}/openmoon}"
cache="${XDG_CACHE_HOME:-$HOME/.cache}/openmoon"
mkdir -p "$OPENMOON_ROOT"/{config,skills,workspace} "$cache"
export OPENMOON_CLIENT="$app/bin/openmoon"
if ! ldd "$OPENMOON_CLIENT" >/dev/null 2>&1; then
    command -v cargo >/dev/null || { echo '当前系统无法运行预编译客户端，请安装 Rust/Cargo 后重试。' >&2; exit 1; }
    cargo build --manifest-path "$app/native/Cargo.toml" --locked --release --target-dir "$cache/native"
    export OPENMOON_CLIENT="$cache/native/release/openmoon"
fi
cd "$OPENMOON_ROOT/workspace"
python3 -c 'import sys; sys.exit(sys.version_info < (3,10))' || { echo '需要 Python 3.10+ 和 venv' >&2; exit 1; }
venv="$cache/venv-$(python3 -c 'import sys;print(sys.implementation.cache_tag)')"
if [[ ! -x $venv/bin/python ]]; then python3 -m venv "$venv"; fi
if ! cmp -s "$app/requirements.txt" "$venv/.requirements"; then
    if command -v uv >/dev/null; then
        uv pip install --python "$venv/bin/python" -r "$app/requirements.txt"
    else
        "$venv/bin/python" -m pip install --disable-pip-version-check -r "$app/requirements.txt"
    fi
    cp "$app/requirements.txt" "$venv/.requirements"
fi
export PYTHONPATH="$app/src" PYTHONDONTWRITEBYTECODE=1 PYTHONNOUSERSITE=1
exec "$venv/bin/python" -m openmoon.desktop
