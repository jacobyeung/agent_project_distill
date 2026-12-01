#!/usr/bin/env bash
# Lane nav_explore_1201: fallback cross-check of the ranking by Codex gpt-6.2-astra (high effort, read-only sandbox),
# wrapped in lanemsg. Output: reports/review_nav_exploration_astra.md; transcript under stage/nav_explore/codex_read/.
export PATH="/home/jjyeung/.local/bin:/home/jjyeung/.gemini/bin:$PATH"
W=/scratch/jjyeung/orch_home_distill/bluesky_20261128
C=${W}/stage/nav_explore/codex_read
cd /tmp || exit 1
lanemsg register spatial_v2_v11/nav_explore_astra >"${C}/register.log" 2>&1
lanemsg run spatial_v2_v11/nav_explore_astra -- timeout 40m codex exec -m gpt-6.2-astra -c model_reasoning_effort=high \
  --sandbox read-only --skip-git-repo-check -C "${W}" -o "${W}/reports/review_nav_exploration_astra.md" \
  "$(cat "${C}/prompt.md")" >"${C}/transcript.log" 2>&1
echo "ASTRA_EXIT rc=$? $(date -u +%FT%TZ)" >>"${C}/exit.txt"
