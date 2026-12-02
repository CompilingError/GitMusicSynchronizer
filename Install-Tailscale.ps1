#Requires -Version 5.1
<#
.SYNOPSIS
Installs the signed Tailscale stable MSI on Windows.
.DESCRIPTION
Run on either Windows computer. After installation, sign in from the
Tailscale tray icon using the same private Tailscale network on both PCs.
Use -WhatIf to see the target architecture before downloading or installing.
#>
[CmdletBinding(SupportsShouldProcess)]
param()

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

if ([Environment]::OSVersion.Platform -ne [PlatformID]::Win32NT) {
    throw 'This installer requires Windows.'
}

if (Get-Service -Name 'Tailscale' -ErrorAction SilentlyContinue) {
    Write-Host 'Tailscale is already installed. Open its tray icon to check your connection or sign in.'
    return
}

$architecture = $env:PROCESSOR_ARCHITEW6432
if (-not $architecture) {
    $architecture = $env:PROCESSOR_ARCHITECTURE
}
if ($architecture -notin 'AMD64', 'ARM64', 'x86') {
    throw "Unsupported Windows architecture: $architecture"
}

# Use only the architecture-specific MSI for the current official stable release.
$packages = 'https://dl.tailscale.com/stable/'
$msiPattern = 'tailscale-setup-\d+\.\d+\.\d+-' + $architecture.ToLowerInvariant() + '\.msi'
if (-not $PSCmdlet.ShouldProcess("Tailscale stable ($architecture)", 'Download, verify, and install')) {
    return
}

$packageList = Invoke-WebRequest -Uri $packages -UseBasicParsing -MaximumRedirection 0 -TimeoutSec 30
$linkPattern = 'href=["''](?:(?:https://dl\.tailscale\.com)?/stable/|\./)?(?<file>' +
    $msiPattern + ')["'']'
$match = [regex]::Match($packageList.Content, $linkPattern)
if (-not $match.Success) {
    throw "The official stable page did not list an MSI for $architecture."
}
$filename = $match.Groups['file'].Value
$installerUrl = $packages + $filename

$cache = Join-Path ([Environment]::GetFolderPath('LocalApplicationData')) (
    'GitMusicSync-Tailscale-' + [guid]::NewGuid().ToString('N')
)
New-Item -ItemType Directory -Path $cache | Out-Null
$installer = Join-Path $cache $filename

try {
    Write-Host "Downloading $installerUrl"
    Invoke-WebRequest -Uri $installerUrl -OutFile $installer -UseBasicParsing `
        -MaximumRedirection 0 -TimeoutSec 180

    $signature = Get-AuthenticodeSignature -LiteralPath $installer
    if ($signature.Status -ne 'Valid' -or $null -eq $signature.SignerCertificate) {
        throw "Installer signature verification failed: $($signature.Status)."
    }
    $publisher = $signature.SignerCertificate.GetNameInfo(
        [System.Security.Cryptography.X509Certificates.X509NameType]::SimpleName, $false
    )
    if ($publisher -notin 'Tailscale Inc.', 'Tailscale Inc', 'Tailscale, Inc.', 'Tailscale, Inc') {
        throw "Installer was signed by an unexpected publisher: $publisher."
    }

    Write-Host "Verified publisher: $publisher. Approve the Windows installation prompt if shown."
    $msiexec = Join-Path ([Environment]::SystemDirectory) 'msiexec.exe'
    $arguments = @('/i', ('"' + $installer + '"'), '/passive', '/norestart')
    $process = Start-Process -FilePath $msiexec -ArgumentList $arguments -Verb RunAs `
        -Wait -PassThru

    if ($process.ExitCode -eq 3010 -or $process.ExitCode -eq 1641) {
        Write-Host 'Tailscale installed. Restart Windows before signing in.'
        return
    }
    if ($process.ExitCode -ne 0) {
        throw "Windows Installer returned exit code $($process.ExitCode)."
    }
    if (-not (Get-Service -Name 'Tailscale' -ErrorAction SilentlyContinue)) {
        throw 'Windows Installer finished, but the Tailscale service could not be found.'
    }
    Write-Host 'Tailscale installed. Open its notification-area icon and select Log in.'
}
finally {
    if (Test-Path -LiteralPath $installer) {
        Remove-Item -LiteralPath $installer -ErrorAction Continue
    }
    Remove-Item -LiteralPath $cache -ErrorAction Continue
}
