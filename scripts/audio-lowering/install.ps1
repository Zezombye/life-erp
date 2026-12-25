#Requires -RunAsAdministrator
<#
.SYNOPSIS
Installs the audio-lowering APO on one playback device. Restarts the Windows Audio service, so all sound stops for a moment.

.DESCRIPTION
The level is left as it is (0 dB, no attenuation, on a first install), so installing changes nothing audible. Set it afterwards with set-level.ps1.
#>
param(
    # Part of the name of the playback device to attenuate, as shown in the Sound control panel.
    [string]$Device = 'KT USB Audio',
    # Account that may change the level without elevation. Defaults to the account running this script.
    [string]$LevelUser = [Security.Principal.WindowsIdentity]::GetCurrent().Name,
    # Lets the audio engine load unsigned APOs (DisableProtectedAudioDG=1). Only use it if status.ps1 shows that the APO does not load without it.
    [switch]$AllowUnsignedApo
)

. "$PSScriptRoot\common.ps1"

function Grant-KeyAccess([string]$Path, [Security.Principal.SecurityIdentifier]$Sid, [string]$Rights) {
    $key = Open-HklmKey $Path 'ReadKey, ChangePermissions'
    $acl = $key.GetAccessControl([Security.AccessControl.AccessControlSections]::Access)
    $rule = New-Object Security.AccessControl.RegistryAccessRule ($Sid, [Security.AccessControl.RegistryRights]$Rights, [Security.AccessControl.AccessControlType]::Allow)
    $acl.AddAccessRule($rule)
    $key.SetAccessControl($acl)
}

# Everything that can be checked is checked before anything is changed.
$source = Join-Path $PSScriptRoot "build\$ApoDllName"
if (-not (Test-Path -LiteralPath $source -PathType Leaf)) { throw "$source not found: run build.bat first" }
$endpoint = Get-TargetEndpoint $Device
if (-not $endpoint.HasFxProperties) { throw "`"$($endpoint.Name)`" has no FxProperties registry key, so there is nowhere to attach an effect" }
if ($endpoint.EfxClsid -and $endpoint.EfxClsid -ne $ApoClsid) { throw "`"$($endpoint.Name)`" already has another endpoint effect ($($endpoint.EfxClsid)). Refusing to replace it." }
$levelSid = (New-Object Security.Principal.NTAccount $LevelUser).Translate([Security.Principal.SecurityIdentifier])
$localService = New-Object Security.Principal.SecurityIdentifier 'S-1-5-19' # the account the audio engine runs as

Write-Host "Device: $($endpoint.Name)  $($endpoint.Id)"
Write-Host 'Stopping the Windows Audio service: all sound stops until the installation is over'
Stop-Service -Name Audiosrv -Force
try {
    Wait-AudioEngineExit

    $target = Join-Path $InstallDir $ApoDllName
    Write-Host "Copying the APO to $target"
    New-Item -ItemType Directory -Path $InstallDir -Force | Out-Null
    Copy-Item -LiteralPath $source -Destination $target -Force

    Write-Host 'Registering the APO'
    $regsvr32 = Start-Process -FilePath (Join-Path $env:SystemRoot 'System32\regsvr32.exe') -ArgumentList '/s', "`"$target`"" -Wait -PassThru
    if ($regsvr32.ExitCode -ne 0) { throw "regsvr32 failed with exit code $($regsvr32.ExitCode)" }

    Write-Host "Creating HKLM\$LevelKeyPath (level writable by $LevelUser)"
    $hklm = Open-Hklm
    $levelKey = $hklm.CreateSubKey($LevelKeyPath)
    if ($null -eq $levelKey.GetValue($LevelValueName)) { $levelKey.SetValue($LevelValueName, 0, [Microsoft.Win32.RegistryValueKind]::DWord) }
    $hklm.CreateSubKey($StatusKeyPath) | Out-Null
    Grant-KeyAccess $LevelKeyPath $levelSid 'QueryValues, SetValue'
    Grant-KeyAccess $StatusKeyPath $localService 'QueryValues, SetValue'

    Write-Host 'Attaching the APO to the device as its endpoint effect'
    $fx = Open-HklmKey "$RenderKeyPath\$($endpoint.Id)\FxProperties" 'QueryValues, SetValue'
    $fx.SetValue($EfxClsidValueName, $ApoClsid, [Microsoft.Win32.RegistryValueKind]::String)
    $fx.SetValue($EfxModesValueName, [string[]]@($DefaultProcessingMode), [Microsoft.Win32.RegistryValueKind]::MultiString)

    if ($AllowUnsignedApo) {
        Write-Host 'Allowing unsigned APOs (DisableProtectedAudioDG=1)'
        $audio = Open-HklmKey $AudioKeyPath 'QueryValues, SetValue'
        $audio.SetValue('DisableProtectedAudioDG', 1, [Microsoft.Win32.RegistryValueKind]::DWord)
    }
}
finally {
    Write-Host 'Starting the Windows Audio service'
    Start-Service -Name Audiosrv
}

Write-Host ''
Write-Host "Installed. Current level: $(Format-Level ((Open-Hklm).OpenSubKey($LevelKeyPath).GetValue($LevelValueName)))"
Write-Host 'Play something, then run status.ps1 to see whether the audio engine loaded the APO. Change the level with set-level.ps1.'
