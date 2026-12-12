if status is-interactive; and not set -q _faultline_fish_loaded
    set -g _faultline_fish_loaded 1
    set -g _faultline_executable $argv[1]

    function _faultline_fish_after --on-event fish_postexec
        set -l previous $status
        if test "$previous" -gt 0; and test "$previous" -ne 130
            set -g _faultline_last_command $argv[1]
            set -g _faultline_last_status $previous
        end
    end

    function _faultline_fish_explain
        if set -q _faultline_last_status
            printf '%s\n' "$_faultline_last_command" | command "$_faultline_executable" _hook "$_faultline_last_status" --manual
        else
            printf '%s\n' 'Faultline has no recent failed command in this session.'
        end
    end

    for shortcut in fl wtf
        if not functions -q $shortcut; and not command -q $shortcut
            functions -c _faultline_fish_explain $shortcut
        end
    end
end
