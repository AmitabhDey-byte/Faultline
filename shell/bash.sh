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
    local rc=$? entry number previous=${_faultline_history_number-} cmd
    local ran=${_faultline_command_started+x}
    local own_command='*[[:space:];|&(/]faultline[[:space:];|&)]*'
    unset _faultline_command_started
    entry=$(HISTTIMEFORMAT= builtin history 1)
    entry=${entry#"${entry%%[![:blank:]]*}"}
    number=${entry%%[!0-9]*}
    entry=${entry#"$number"}
    entry=${entry#\*}
    cmd=${entry#"${entry%%[![:blank:]]*}"}
    _faultline_history_number=${number:-0}
    if [[ $rc != 0 && $rc != 130 && " $cmd " != $own_command &&
          ( -n $ran || ( -n $previous && -n $number && $number != "$previous" ) ) ]] &&
       type -P "$_faultline_executable" >/dev/null 2>&1; then
        if [[ $number == "$previous" ]]; then
            cmd=''
        fi
        command "$_faultline_executable" _hook "$rc" <<< "$cmd" || :
    fi
    return "$rc"
}

if [[ $(declare -p PROMPT_COMMAND 2>/dev/null) == 'declare -a'* ]]; then
    PROMPT_COMMAND=(_faultline_bash_prompt "${PROMPT_COMMAND[@]}")
else
    PROMPT_COMMAND="_faultline_bash_prompt${PROMPT_COMMAND:+; $PROMPT_COMMAND}"
fi
