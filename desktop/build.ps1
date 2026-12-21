param([string]$Package)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$target = Join-Path $root 'runtime\desktop'
if ($Package) {
    if ((Get-FileHash -Algorithm SHA256 -LiteralPath $Package).Hash -ne 'ce932a5fc2e49a050839434eec3d31f8ff0b7cb8e2ffcc79cb541b256f4b1f2b') {
        throw 'Expected the Microsoft.Web.WebView2 1.0.4402.50 NuGet package.'
    }
    [IO.Directory]::CreateDirectory($target) | Out-Null
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $archive = [IO.Compression.ZipFile]::OpenRead((Resolve-Path -LiteralPath $Package).Path)
    try {
        foreach ($name in 'lib/net462/Microsoft.Web.WebView2.WinForms.dll','lib/net462/Microsoft.Web.WebView2.Core.dll',
                           'runtimes/win-x64/native/WebView2Loader.dll','LICENSE.txt','NOTICE.txt') {
            $entry = $archive.GetEntry($name)
            [IO.Compression.ZipFileExtensions]::ExtractToFile($entry, (Join-Path $target $entry.Name), $true)
        }
    } finally { $archive.Dispose() }
}
$compiler = "$env:WINDIR\Microsoft.NET\Framework64\v4.0.30319\csc.exe"
& $compiler /nologo /target:winexe /platform:x64 /optimize+ /codepage:65001 "/win32icon:$PSScriptRoot\AstrNa.ico" /r:System.Windows.Forms.dll /r:System.Drawing.dll /r:System.Web.Extensions.dll "/r:$target\Microsoft.Web.WebView2.Core.dll" "/r:$target\Microsoft.Web.WebView2.WinForms.dll" "/out:$target\Examiner.exe" "$PSScriptRoot\Window.cs"
if ($LASTEXITCODE -ne 0) { throw 'WebView2 window build failed' }
