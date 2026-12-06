# Materialize cases.tsv under the skills directory given as the first argument
# (PowerShell twin of materialize.sh). Prints the case names in file order.
param([Parameter(Mandatory = $true)][string]$Skills)
$ErrorActionPreference = 'Stop'
$utf8 = New-Object System.Text.UTF8Encoding($false)
function Unescape([string]$s) {
    $sb = New-Object System.Text.StringBuilder
    for ($i = 0; $i -lt $s.Length; $i++) {
        $c = $s[$i]
        if ($c -ne '\' -or $i + 1 -eq $s.Length) { [void]$sb.Append($c); continue }
        $i++
        switch ($s[$i]) { 'n' { [void]$sb.Append("`n") } 'r' { [void]$sb.Append("`r") } 't' { [void]$sb.Append("`t") } default { [void]$sb.Append($s[$i]) } }
    }
    return $sb.ToString()
}
function Write-Bytes([string]$Path, [byte[]]$Bytes) {
    New-Item -ItemType Directory -Force -Path (Split-Path -Parent $Path) | Out-Null
    [IO.File]::WriteAllBytes($Path, $Bytes)
}
New-Item -ItemType Directory -Force -Path $Skills | Out-Null
$seen = @{}
foreach ($line in [IO.File]::ReadAllLines((Join-Path $PSScriptRoot 'cases.tsv'), $utf8)) {
    if (-not $line -or $line.StartsWith('#')) { continue }
    $name, $op, $path, $arg = $line.Split("`t", 4)
    if (-not $seen.ContainsKey($name)) { $seen[$name] = 1; Write-Output $name }
    $full = Join-Path $Skills $path
    switch ($op) {
        'dir' { New-Item -ItemType Directory -Force -Path $full | Out-Null }
        'file' { Write-Bytes $full $utf8.GetBytes((Unescape $arg)) }
        'repeat' { for ($i = 1; $i -le [int]$arg; $i++) { Write-Bytes ($full.Replace('%03d', $i.ToString('000'))) $utf8.GetBytes([string]$i) } }
        'big' { $b = New-Object byte[] ([int]$arg); for ($i = 0; $i -lt $b.Length; $i++) { $b[$i] = 0x78 }; Write-Bytes $full $b }
        'link' {
            $parent = Split-Path -Parent $full
            New-Item -ItemType Directory -Force -Path $parent | Out-Null
            if ([Environment]::OSVersion.Platform -eq 'Win32NT') {
                # Windows PowerShell 5.1's New-Item refuses a missing target and
                # resolves a relative one against the current directory, so the
                # link would not match the sh and Go materializers. mklink keeps
                # the relative target as written.
                $target = $arg.Replace('/', '\')
                $kind = if (Test-Path -LiteralPath (Join-Path $parent $target) -PathType Container) { '/D ' } else { '' }
                cmd /c "mklink $kind`"$full`" `"$target`"" | Out-Null
                if ($LASTEXITCODE -ne 0) { throw "mklink failed for $full" }
            } else {
                New-Item -ItemType SymbolicLink -Path $full -Value $arg | Out-Null
            }
        }
        default { throw "unknown op $op" }
    }
}
