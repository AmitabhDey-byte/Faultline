[[ -o interactive && -t 0 && -t 2 && ! ${_faultline_loaded-} ]] || return 0
typeset -g _faultline_loaded=1 _faultline_command=''
typeset -ga preexec_functions precmd_functions

_faultline_zsh_preexec() {
    _faultline_command=$1
}

_faultline_zsh_precmd() {
    local rc=$? cmd=$_faultline_command
    local own_command='*[[:space:];|&(/]faultline[[:space:];|&)]*'
    _faultline_command=''
    if [[ $rc != 0 && $rc != 130 && -n $cmd && " $cmd " != ${~own_command} ]] &&
       whence -p faultline >/dev/null 2>&1; then
        command faultline _hook "$rc" <<< "$cmd" || :
    fi
    return 0
}

preexec_functions=(_faultline_zsh_preexec "${preexec_functions[@]}")
precmd_functions=(_faultline_zsh_precmd "${precmd_functions[@]}")
