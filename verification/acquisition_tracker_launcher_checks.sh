#!/usr/bin/env bash
# Source the launcher with a stand-in exec to verify its arguments without running the tracker.
set -euo pipefail

repo_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
launcher="$repo_dir/scripts/track_all.sh"
expected_script="$repo_dir/scripts/track_all.py"

exec() {
  [[ "$#" == 2 && "$1" == "$expected_python" && "$2" == "$expected_script" ]]
  [[ "$PYTHONIOENCODING" == utf-8 ]]
  printf 'PASS: %s selects %s with UTF-8 encoding\n' "$case_name" "$1"
}

(
  case_name='explicit override'
  expected_python='configured-python'
  export LIT_PYTHON="$expected_python"
  source "$launcher"
)

(
  case_name='platform default'
  unset LIT_PYTHON
  case "$OSTYPE" in
    msys* | cygwin*)
      expected_python="$(cygpath -u "$USERPROFILE")/venvs/literature_management/Scripts/python.exe"
      ;;
    *) expected_python=python3 ;;
  esac
  source "$launcher"
)
