# Stream-convert a large text file to UTF-8 without loading the whole file into memory.
# Prefer scripts/duckdb/10_convert_to_utf8.py for GBK/GB18030; this is a .NET fallback.
#
# Example:
#   .\scripts\duckdb\Convert-ToUtf8.ps1 `
#     -InputPath  D:\duckdb_data\raw\big.txt `
#     -OutputPath D:\duckdb_data\raw\big.utf8.txt `
#     -FromEncoding Default
#
# -FromEncoding:
#   Default  → system ANSI (often GBK on Chinese Windows)
#   GB18030 / UTF8 / Unicode (UTF-16LE) / ...

[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [string]$InputPath,

    [Parameter(Mandatory = $true)]
    [string]$OutputPath,

    [string]$FromEncoding = "Default",

    [int]$BufferChars = 1048576,

    [switch]$Overwrite
)

$ErrorActionPreference = "Stop"

if (-not (Test-Path -LiteralPath $InputPath)) {
    throw "Input not found: $InputPath"
}
if ((Test-Path -LiteralPath $OutputPath) -and -not $Overwrite) {
    throw "Output exists (pass -Overwrite): $OutputPath"
}
$inFull = (Resolve-Path -LiteralPath $InputPath).Path
$outParent = Split-Path -Parent $OutputPath
if (-not $outParent) { $outParent = "." }
if (-not (Test-Path -LiteralPath $outParent)) {
    New-Item -ItemType Directory -Path $outParent -Force | Out-Null
}
$outFull = [System.IO.Path]::GetFullPath((Join-Path $outParent (Split-Path -Leaf $OutputPath)))
if ($inFull -eq $outFull) {
    throw "Input and output must be different paths"
}

function Get-TextEncoding([string]$Name) {
    switch -Regex ($Name) {
        '^(?i)default$' { return [System.Text.Encoding]::Default }
        '^(?i)utf-?8$' { return New-Object System.Text.UTF8Encoding $false }
        '^(?i)utf-?8-?bom$' { return New-Object System.Text.UTF8Encoding $true }
        '^(?i)gbk|cp936$' { return [System.Text.Encoding]::GetEncoding(936) }
        '^(?i)gb18030$' { return [System.Text.Encoding]::GetEncoding("GB18030") }
        '^(?i)unicode|utf-?16(le)?$' { return [System.Text.Encoding]::Unicode }
        default { return [System.Text.Encoding]::GetEncoding($Name) }
    }
}

$srcEnc = Get-TextEncoding $FromEncoding
$dstEnc = New-Object System.Text.UTF8Encoding $false  # no BOM

$inInfo = Get-Item -LiteralPath $InputPath
$total = $inInfo.Length
$sw = [System.Diagnostics.Stopwatch]::StartNew()
$lastReport = 0L

$reader = New-Object System.IO.StreamReader($InputPath, $srcEnc, $true, 1024 * 1024)
$writer = New-Object System.IO.StreamWriter($OutputPath, $false, $dstEnc, 1024 * 1024)
try {
    $buf = New-Object char[] $BufferChars
    while (($n = $reader.Read($buf, 0, $buf.Length)) -gt 0) {
        $writer.Write($buf, 0, $n)
        $pos = $reader.BaseStream.Position
        if (($sw.ElapsedMilliseconds - $lastReport) -ge 2000) {
            $pct = if ($total -gt 0) { 100.0 * $pos / $total } else { 0 }
            $mibs = ($pos / 1MB) / [Math]::Max(0.001, $sw.Elapsed.TotalSeconds)
            Write-Host ("  {0,5:N1}%  {1:N2}/{2:N2} GB  {3:N1} MiB/s" -f $pct, ($pos / 1GB), ($total / 1GB), $mibs)
            $lastReport = $sw.ElapsedMilliseconds
        }
    }
}
finally {
    $writer.Flush()
    $writer.Dispose()
    $reader.Dispose()
}

$outLen = (Get-Item -LiteralPath $OutputPath).Length
Write-Host ("done in {0:N1}s | in={1:N2}GB out={2:N2}GB | {3} -> utf-8 | {4}" -f `
    $sw.Elapsed.TotalSeconds, ($total / 1GB), ($outLen / 1GB), $FromEncoding, $OutputPath)
