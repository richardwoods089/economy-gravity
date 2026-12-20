# Windows PowerShell: .\install.ps1 C:\path\to\repo
param([Parameter(Mandatory=$true)][string]$Repo)
$ErrorActionPreference = "Stop"
$Here = Split-Path -Parent $MyInvocation.MyCommand.Path
python "$Here\te.py" --repo "$Repo" install
python "$Here\te.py" --repo "$Repo" smoke
