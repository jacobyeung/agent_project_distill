cat /project/community/jjyeung/45e92888780e/envs/e_sv.freeze.txt
echo "== importlib versions"
E=/project/community/jjyeung/45e92888780e/envs/e_sv
timeout 60 $E/bin/python -c '
import importlib.metadata as m
for p in ["av","decord","pillow","opencv-python","opencv-python-headless","numpy","torch","torchvision","transformers","tokenizers","qwen-vl-utils","safetensors","accelerate","huggingface-hub","imageio","triton","einops"]:
    try: print(p, m.version(p))
    except Exception as e: print(p, "NOT_INSTALLED")
'
echo "== general nodes"; sinfo -p general -h -N -o "%N %G %c %m %t" | head
sacct -j 177956 -X -o JobID,Partition,QOS,Account,AllocTRES%60,NodeList,State -P
