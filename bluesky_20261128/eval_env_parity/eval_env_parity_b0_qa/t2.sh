for t in 00:45:00 01:00:00 01:30:00; do echo "t=$t"; sbatch --test-only -A mt01 -p general -q general_qos --nodes=1 --ntasks=1 --gpus-per-node=1 -c 16 --mem=128G --time=$t --no-requeue --wrap "true" 2>&1; done
squeue -p general -h -o "%i %u %q %T %M %l %b %R" | head -40
