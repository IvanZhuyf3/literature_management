#!/usr/bin/env bash
set -euo pipefail

script_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
python_exe="${LIT_PYTHON:-}"

if [[ -z "$python_exe" ]]; then
  case "$OSTYPE" in
    msys* | cygwin*)
      profile_dir="$(cygpath -u "${USERPROFILE:?USERPROFILE is required on Windows}")"
      python_exe="$profile_dir/venvs/literature_management/Scripts/python.exe"
      if [[ ! -x "$python_exe" ]]; then
        printf '%s\n' 'Run the project setup.bat or set LIT_PYTHON to an existing Python interpreter.' >&2
        exit 1
      fi
      ;;
    *) python_exe=python3 ;;
  esac
fi

export PYTHONIOENCODING=utf-8
exec "$python_exe" "$script_dir/track_all.py"
