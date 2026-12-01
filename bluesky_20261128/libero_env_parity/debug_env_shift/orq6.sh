S=$(ls -d /project/community/jjyeung/cache/hf/hub/models--Qwen--Qwen3.5-9B/snapshots/*/ 2>/dev/null | head -1)
echo "snapshot $S"; ls -laL $S 2>&1 | grep -v safetensors | head -20
sha256sum $S/preprocessor_config.json $S/video_preprocessor_config.json $S/chat_template.jinja $S/tokenizer_config.json 2>&1 | cut -c1-120
