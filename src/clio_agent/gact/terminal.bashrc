# Keep the person's interactive setup, but write completed history before a forced shutdown.
__clio_history_file=$HISTFILE
if [[ -r ~/.bashrc ]]; then source ~/.bashrc; fi
HISTFILE=$__clio_history_file
unset __clio_history_file
if (( BASH_VERSINFO[0] > 5 || (BASH_VERSINFO[0] == 5 && BASH_VERSINFO[1] >= 1) )); then
    PROMPT_COMMAND+=('builtin history -a')
else
    PROMPT_COMMAND="${PROMPT_COMMAND-}"$'\n''builtin history -a'
fi
