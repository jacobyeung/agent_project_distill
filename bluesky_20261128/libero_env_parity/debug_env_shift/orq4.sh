L=/project/community/jjyeung/45e92888780e/src/LIBERO-plus-main/libero/libero
ls $L/envs/problems | head; 
grep -n -E "horizon_view|vertical_view|scale_factor|end_point_rot|end_point_vertical|np\.random|random\.|offsamples|fovy|set_camera" $L/envs/problems/libero_tabletop_manipulation.py | head -60
