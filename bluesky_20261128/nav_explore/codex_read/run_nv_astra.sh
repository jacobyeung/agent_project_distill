#!/usr/bin/env bash
# Lane nav_explore_1201: cross-check of the ranking by Astra (gpt-6.2-astra, high effort) on the NV inference gateway,
# read-only tools, wrapped in lanemsg (Codex gpt-6.2-astra hit its usage limit at 10:49 ET; Gemini Neon is not answering).
# Output: reports/review_nav_exploration_astra.md; log under stage/nav_explore/codex_read/.
export PATH="/home/jjyeung/.local/bin:/home/jjyeung/.gemini/bin:$PATH"
W=/scratch/jjyeung/orch_home_distill/bluesky_20261128
C=${W}/stage/nav_explore/codex_read
cd /tmp || exit 1
lanemsg register spatial_v2_v11/nav_explore_nvastra >"${C}/register_nv.log" 2>&1
lanemsg run spatial_v2_v11/nav_explore_nvastra -- timeout 40m /home/jjyeung/agent_project/agent/scripts/nv_agent.sh \
  --model astra-6.2 --effort high --read-only -C "${W}" -f "${C}/prompt.md" \
  >"${W}/reports/review_nav_exploration_astra.md" 2>"${C}/nv_astra.err"
echo "NV_ASTRA_EXIT rc=$? $(date -u +%FT%TZ)" >>"${C}/exit.txt"
