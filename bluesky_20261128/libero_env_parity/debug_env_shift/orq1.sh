set -u
L=/project/community/jjyeung/45e92888780e/src/LIBERO-plus-main/libero/libero
M=/project/community/jjyeung/45e92888780e/src/LIBERO-master/libero/libero
echo "== host $(hostname -s) $(date -u +%FT%TZ)"
echo "== env dirs"; ls $L/envs | head -40
echo "== grep cv2/skimage/wand/imagecorruptions/random in plus envs (bounded)"
grep -n -E "import cv2|from cv2|skimage|wand|imagecorruptions|np\.random|random\.|perturb|camera_pos|cam_pos|view_" $L/envs/env_wrapper.py | head -80
echo "== diff env_wrapper master vs plus (stat)"; diff <(cat $M/envs/env_wrapper.py) <(cat $L/envs/env_wrapper.py) | head -150
