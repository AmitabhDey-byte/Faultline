[[ $- == *i* && -t 0 && -t 2 && ! ${_faultline_loaded-} ]] || return 0
_faultline_loaded=1
_faultline_executable=${FAULTLINE_TERMINAL_EXECUTABLE:-${1:-faultline}}

# Bash expands PS0 once for each command it executes, even when HISTCONTROL omits it.
PS0="${PS0-}"'${_faultline_command_started:=}'

if [[ -n ${FAULTLINE_TERMINAL_SESSION-} ]]; then
    printf -v _faultline_reset '\033]777;%s;reset\007' "${FAULTLINE_TERMINAL_SESSION##*/}"
    PS0="${PS0-}$_faultline_reset"
    unset _faultline_reset
fi

_faultline_bash_prompt() {
    local rc=$1 entry number previous=${_faultline_history_number-} cmd stages=''
    local ran=${_faultline_command_started+x}
    local own_command='*[[:space:];|&(/]faultline[[:space:];|&)]*'
    local -a flags=(--pipeline-shell bash)
    shift
    if (( $# >= 2 && $# <= 64 )); then
        printf -v stages '%s,' "$@"
    fi
    unset _faultline_command_started
    entry=$(HISTTIMEFORMAT= builtin history 1)
    entry=${entry#"${entry%%[![:blank:]]*}"}
    number=${entry%%[!0-9]*}
    entry=${entry#"$number"}
    entry=${entry#\*}
    cmd=${entry#"${entry%%[![:blank:]]*}"}
    _faultline_history_number=${number:-0}
    if [[ $rc != 130 && ( $rc != 0 || $stages == *[1-9]* ) && " $cmd " != $own_command &&
          ( -n $ran || ( -n $previous && -n $number && $number != "$previous" ) ) ]] &&
       type -P "$_faultline_executable" >/dev/null 2>&1; then
        if [[ $number == "$previous" ]]; then
            cmd=''
        fi
        [[ -o pipefail ]] && flags+=(--pipefail)
        if [[ -n $stages ]]; then
            flags+=(--stages "$stages")
        fi
        if command "$_faultline_executable" _hook "$rc" "${flags[@]}" <<< "$cmd"; then
            _faultline_last_command=$cmd
            _faultline_last_status=$rc
            _faultline_last_flags=("${flags[@]}")
        fi
    fi
    return "$rc"
}

_faultline_recent() {
    if [[ -n ${_faultline_last_status-} ]]; then
        command "$_faultline_executable" _hook "$_faultline_last_status" "${_faultline_last_flags[@]}" --manual <<< "$_faultline_last_command"
    else
        printf '%s\n' 'Faultline has no recent failed command in this session.'
    fi
}
type fl >/dev/null 2>&1 || eval 'fl() { _faultline_recent; }'
type wtf >/dev/null 2>&1 || eval 'wtf() { _faultline_recent; }'

# Expand both status values before the first prompt command changes them.
# The conditional preserves the status for other hooks without firing ERR again.
_faultline_prompt_command='_faultline_bash_prompt "$?" "${PIPESTATUS[@]}" && :'
if [[ $(declare -p PROMPT_COMMAND 2>/dev/null) == 'declare -a'* ]]; then
    PROMPT_COMMAND=("$_faultline_prompt_command" "${PROMPT_COMMAND[@]}")
else
    PROMPT_COMMAND="$_faultline_prompt_command${PROMPT_COMMAND:+; $PROMPT_COMMAND}"
fi
unset _faultline_prompt_command
