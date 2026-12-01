V=/project/community/jjyeung/45e92888780e
P=$V/src/LIBERO-plus-main/libero/libero
ls -la $P | head -30
echo "== assets entry"; ls -lad $P/assets; readlink -f $P/assets
echo "== plus assets top"; ls $P/assets 2>&1 | head -20
echo "== grep asset path usage in plus envs (bounded)"; grep -rn -E 'get_libero_path\("assets"\)|assets_path|os.path.dirname\(__file__\).*assets|"assets"' $P/envs/*.py $P/envs/arenas/*.py $P/envs/objects/*.py $P/utils/*.py 2>/dev/null | cut -c1-200 | head -20
