function lazygit --description 'Open Lazygit with the repository name in the terminal title' --wraps lazygit
    set -l args $argv
    if isatty stdout; and argparse --move-unknown p/path= -- $argv 2>/dev/null
        set -q _flag_path; or set _flag_path $PWD
        set -l root (command git -C "$_flag_path" rev-parse --show-toplevel 2>/dev/null)
        test -n "$root"; or set root "$_flag_path"

        set -l name (path basename -- "$root" | string replace -ra '[[:cntrl:]]' "")
        printf '\e]2;lazygit | %s\a' "$name"
    end
    command lazygit $args
end
