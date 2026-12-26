#!/usr/bin/env bash
# Before and after for each blocker, on local fixture pages. No network, no keys.
#   bash demo.sh          all scenes, one after another
#   bash demo.sh --step   wait for Enter between scenes (for recording)
#   bash demo.sh 3        only the scene for blocker 3
cd "$(dirname "$0")" || exit 1
python3 tests/demo.py "$@" || exit $?
case " $* " in *[0-9]*) exit 0 ;; esac          # the closing lines belong to the full demo only
cat <<'END'
Recorded results, 26 December 2026 (not measured by this demo)
  Practice runs on the hub   12, 26, 41, 45, 51, 52, 54 of 55
  Median, run 7              462 tokens a task
  Hold-out questions         19 of 23 first pieces hold the fact
END
