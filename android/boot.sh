#!/data/data/com.termux/files/usr/bin/bash
cd "$HOME/roundbot" || exit 1
tmux has-session -t rounds 2>/dev/null || tmux new-session -d -s rounds 'bash run.sh'
