#Requires -RunAsAdministrator
<#
.SYNOPSIS
Removes the audio-lowering APO from every playback device it is attached to. Restarts the Windows Audio service, so all sound stops for a moment.

.DESCRIPTION
Once the APO is gone, nothing attenuates the device any more: turn the device volume down first if it was raised to compensate.
#>
. "$PSScriptRoot\common.ps1"

Write-Host 'Stopping the Windows Audio service: all sound stops until the removal is over'
Stop-Service -Name Audiosrv -Force
try {
    Wait-AudioEngineExit
    $hklm = Open-Hklm

    foreach ($endpoint in @(Get-RenderEndpoints | Where-Object { $_.EfxClsid -eq $ApoClsid })) {
        Write-Host "Detaching from $($endpoint.Name)  $($endpoint.Id)"
        $fx = Open-HklmKey "$RenderKeyPath\$($endpoint.Id)\FxProperties" 'QueryValues, SetValue'
        $fx.DeleteValue($EfxClsidValueName)
        if ($null -ne $fx.GetValue($EfxModesValueName)) { $fx.DeleteValue($EfxModesValueName) }
    }

    # The registrations are removed straight from the registry rather than through the DLL, so that this also works if the DLL is already gone.
    foreach ($path in @($ApoKeyPath, $ClassKeyPath, $LevelKeyPath)) {
        if ($null -ne $hklm.OpenSubKey($path)) {
            Write-Host "Removing HKLM\$path"
            $hklm.DeleteSubKeyTree($path)
        }
    }

    if (Test-Path -LiteralPath $InstallDir) {
        Write-Host "Removing $InstallDir"
        Remove-Item -LiteralPath $InstallDir -Recurse -Force
    }
}
finally {
    Write-Host 'Starting the Windows Audio service'
    Start-Service -Name Audiosrv
}

if ($null -ne (Open-Hklm).OpenSubKey($AudioKeyPath).GetValue('DisableProtectedAudioDG')) {
    Write-Host "Left in place: HKLM\$AudioKeyPath\DisableProtectedAudioDG. Remove it by hand if nothing else needs unsigned APOs."
}
Write-Host 'Uninstalled.'
