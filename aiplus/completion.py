"""Sinh script tự điền lệnh (tab completion) cho bash/zsh/powershell."""

from __future__ import annotations

SUBCOMMANDS = ["chat", "tui", "serve", "run", "agent", "models", "auth", "config", "session",
               "doctor", "completion", "undo"]
SLASH = ["/help", "/exit", "/new", "/save", "/load", "/sessions", "/clear", "/model", "/models",
         "/add", "/drop", "/files", "/context", "/ls", "/cat", "/grep", "/shell", "/diff",
         "/apply", "/undo", "/init", "/review", "/compact", "/stats", "/retry", "/export"]


def _bash() -> str:
    subs = " ".join(SUBCOMMANDS)
    return f"""# Bổ sung cho bash — lưu vào ~/.bashrc hoặc chạy trực tiếp.
_aiplus() {{
    local cur prev
    COMPREPLY=()
    cur="${{COMP_WORDS[COMP_CWORD]}}"
    prev="${{COMP_WORDS[COMP_CWORD-1]}}"
    if [[ $COMP_CWORD -eq 1 ]]; then
        COMPREPLY=( $(compgen -W "{subs} --help --version" -- "$cur") )
        return 0
    fi
    case "$prev" in
        config) COMPREPLY=( $(compgen -W "get set unset list path edit" -- "$cur") );;
        session) COMPREPLY=( $(compgen -W "list show new rm export prune" -- "$cur") );;
        completion) COMPREPLY=( $(compgen -W "bash zsh powershell" -- "$cur") );;
        --model|--temp|--top-p|--rep|--extra|--out|--session|--file|--add)
            COMPREPLY=( $(compgen -f -- "$cur") );;
    esac
}}
complete -F _aiplus aiplus
"""


def _zsh() -> str:
    subs = " ".join(SUBCOMMANDS)
    return f"""#compdef aiplus
# Bổ sung cho zsh — lưu vào file trong $fpath, ví dụ ~/.zsh/completions/_aiplus
_aiplus() {{
  local -a commands
  commands=({subs})
  _arguments '1: :->sub' '*:: :->args'
  case $state in
    sub)
      _describe 'lệnh aiplus' commands ;;
    args)
      case $words[1] in
        config) _values 'hành động' get set unset list path edit ;;
        session) _values 'hành động' list show new rm export prune ;;
        completion) _values 'shell' bash zsh powershell ;;
        *) _files ;;
      esac ;;
  esac
}}
_aiplus "$@"
"""


def _powershell() -> str:
    return """# Bổ sung cho PowerShell — thêm vào $PROFILE của bạn.
Register-ArgumentCompleter -CommandName aiplus -ScriptBlock {
    param($wordToComplete, $commandAst, $cursorPosition)
    $subcommands = @("chat","tui","serve","run","agent","models","auth","config","session","doctor","completion","undo","--help","--version")
    $elements = $commandAst.CommandElements
    # Sau `config` / `session` thì gợi ý hành động con.
    if ($elements.Count -ge 3 -and $elements[1].Value -eq "config") {
        @("get","set","unset","list","path","edit") |
            Where-Object { $_ -like "$wordToComplete*" } |
            ForEach-Object { [System.Management.Automation.CompletionResult]::new($_, $_, 'ParameterValue', $_) }
        return
    }
    if ($elements.Count -ge 3 -and $elements[1].Value -eq "session") {
        @("list","show","new","rm","export","prune") |
            Where-Object { $_ -like "$wordToComplete*" } |
            ForEach-Object { [System.Management.Automation.CompletionResult]::new($_, $_, 'ParameterValue', $_) }
        return
    }
    if ($elements.Count -ge 3 -and $elements[1].Value -eq "completion") {
        @("bash","zsh","powershell") |
            Where-Object { $_ -like "$wordToComplete*" } |
            ForEach-Object { [System.Management.Automation.CompletionResult]::new($_, $_, 'ParameterValue', $_) }
        return
    }
    $subcommands |
        Where-Object { $_ -like "$wordToComplete*" } |
        ForEach-Object { [System.Management.Automation.CompletionResult]::new($_, $_, 'ParameterValue', $_) }
}
"""


def get_completion(shell: str) -> str:
    shell = (shell or "").lower()
    if shell == "bash":
        return _bash()
    if shell == "zsh":
        return _zsh()
    if shell in {"powershell", "pwsh"}:
        return _powershell()
    raise ValueError(f"Shell không hỗ trợ: {shell}. Chỉ có bash, zsh, powershell.")
