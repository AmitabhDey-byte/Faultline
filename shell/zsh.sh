[[ -o interactive && -t 0 && -t 2 && ! ${_faultline_loaded-} ]] || return 0
typeset -g _faultline_loaded=1 _faultline_command=''
typeset -g _faultline_executable=${FAULTLINE_TERMINAL_EXECUTABLE:-${1:-faultline}}
typeset -ga preexec_functions precmd_functions

_faultline_zsh_preexec() {
    _faultline_command=$1
    if [[ -n ${FAULTLINE_TERMINAL_SESSION-} ]]; then
        printf '\033]777;%s;reset\007' "${FAULTLINE_TERMINAL_SESSION##*/}"
    fi
}

_faultline_zsh_precmd() {
    local rc=$? cmd=$_faultline_command stages="${(j:,:)pipestatus[@]}"
    local own_command='*[[:space:];|&(/]faultline[[:space:];|&)]*'
    local -a flags=(--pipeline-shell zsh)
    _faultline_command=''
    if [[ $rc != 130 && ( $rc != 0 || ( $stages == *,* && $stages == *[1-9]* ) ) &&
          -n $cmd && " $cmd " != ${~own_command} ]] &&
       whence -p "$_faultline_executable" >/dev/null 2>&1; then
        [[ -o pipefail ]] && flags+=(--pipefail)
        if [[ $stages == *,* && ${#stages} -le 256 ]]; then
            flags+=(--stages "$stages")
        fi
        if command "$_faultline_executable" _hook "$rc" "${flags[@]}" <<< "$cmd"; then
            typeset -g _faultline_last_command=$cmd _faultline_last_status=$rc
            typeset -ga _faultline_last_flags
            _faultline_last_flags=("${flags[@]}")
        fi
    fi
    return 0
}

_faultline_recent() {
    if [[ -n ${_faultline_last_status-} ]]; then
        command "$_faultline_executable" _hook "$_faultline_last_status" "${_faultline_last_flags[@]}" --manual <<< "$_faultline_last_command"
    else
        printf '%s\n' 'Faultline has no recent failed command in this session.'
    fi
}
whence fl >/dev/null 2>&1 || eval 'fl() { _faultline_recent; }'
whence wtf >/dev/null 2>&1 || eval 'wtf() { _faultline_recent; }'

preexec_functions=(_faultline_zsh_preexec "${preexec_functions[@]}")
precmd_functions=(_faultline_zsh_precmd "${precmd_functions[@]}")
