L=/project/community/jjyeung/45e92888780e/src/LIBERO-plus-main/libero/libero
M=/project/community/jjyeung/45e92888780e/src/LIBERO-master/libero/libero
echo "== plus bddl_base_domain grep"; grep -n -E "horizon_view|vertical_view|scale_factor|end_point|np\.random|random\.|def seed|def _reset_internal|def _setup_camera|camera|offsamples|init_state" $L/envs/bddl_base_domain.py | head -80
echo "== master vs plus bddl_base_domain diff (head)"; diff $M/envs/bddl_base_domain.py $L/envs/bddl_base_domain.py | head -120
echo "== arenas grep"; grep -rn -E "horizon_view|scale_factor|np\.random|offsamples|camera" $L/envs/arenas/*.py | head -40
