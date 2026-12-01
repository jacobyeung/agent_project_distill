date -u +%FT%TZ
squeue -j 177964 -h -o "%i %T %M %l %R %S" 2>&1
scontrol show job 177964 2>/dev/null | grep -o -E "(StartTime|Partition|QOS|TRES|NodeList)=[^ ]*" | tr '\n' ' '; echo
