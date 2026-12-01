date -u
squeue -u jjyeung -h -o "%i %j %P %q %T %M %l %D %b %R"
echo "== sinfo general"; sinfo -p general -h -o "%P %a %l %D %t %G" | head
echo "== pip list"
E=/project/community/jjyeung/45e92888780e/envs/e_sv
ls -la $E/bin/python
$E/bin/python -m pip list 2>/dev/null | grep -i -E "^(av|decord|pillow|opencv|numpy|torch|torchvision|transformers|tokenizers|qwen|safetensors|accelerate|huggingface|imageio|triton|flash|einops) " ; echo "rc=$?"
ls -la /project/community/jjyeung/45e92888780e/envs/ | head
S=/project/community/jjyeung/cache/hf/hub/models--Qwen--Qwen3.5-9B/snapshots/c202236235762e1c871ad0ccb60c8ee5ba337b9a
ls -la $S | head -20
