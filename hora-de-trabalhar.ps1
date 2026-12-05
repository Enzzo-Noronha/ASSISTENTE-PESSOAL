# Inicia o reconhecedor offline. Mantém o mesmo comando PowerShell anterior.
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$python = Join-Path $root '.voice-env\Scripts\python.exe'
$listener = Join-Path $root 'hora-de-trabalhar.py'

if (-not (Test-Path -LiteralPath $python)) {
    Write-Error 'O ambiente de voz nao foi encontrado. Execute a configuracao do projeto novamente.'
    exit 1
}

& $python $listener
