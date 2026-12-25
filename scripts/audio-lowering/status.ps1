<#
.SYNOPSIS
Shows the state of the audio-lowering APO: what is built, installed and attached, the level, and what the APO itself last reported from inside the audio engine. Changes nothing.

.DESCRIPTION
Run it elevated to also see whether audiodg.exe currently has the DLL loaded.
#>
. "$PSScriptRoot\common.ps1"

function Format-FileTime($Ticks) {
    if ($null -eq $Ticks) { return 'never' }
    [DateTime]::FromFileTime($Ticks).ToString('yyyy-MM-dd HH:mm:ss')
}

function Format-Result($Value) {
    if ($null -eq $Value) { return 'never called' }
    $result = ConvertTo-UInt32 $Value
    $code = '0x{0:X8}' -f $result
    switch ($result) {
        0 { "$code (accepted)" }
        1 { "$code (asked for another format)" }
        2289893379 { "$code (format not supported)" } # APOERR_FORMAT_NOT_SUPPORTED, 0x887D0003
        default { "$code (failed)" }
    }
}

$hklm = Open-Hklm
$built = Join-Path $PSScriptRoot "build\$ApoDllName"
$installed = Join-Path $InstallDir $ApoDllName

Write-Host '== Files =='
$builtExists = Test-Path -LiteralPath $built -PathType Leaf
$installedExists = Test-Path -LiteralPath $installed -PathType Leaf
Write-Host "Built:      $(if ($builtExists) { $built } else { 'no (run build.bat)' })"
Write-Host "Installed:  $(if ($installedExists) { $installed } else { 'no' })"
if ($builtExists -and $installedExists -and (Get-FileHash -LiteralPath $built).Hash -ne (Get-FileHash -LiteralPath $installed).Hash) {
    Write-Host '            the installed copy differs from the build: run install.ps1 to update it'
}

Write-Host ''
Write-Host '== Registration =='
$server = $hklm.OpenSubKey("$ClassKeyPath\InprocServer32")
Write-Host "COM class:  $(if ($null -ne $server) { $server.GetValue('') } else { 'not registered' })"
Write-Host "APO entry:  $(if ($null -ne $hklm.OpenSubKey($ApoKeyPath)) { 'registered' } else { 'not registered' })"
$protection = $hklm.OpenSubKey($AudioKeyPath).GetValue('DisableProtectedAudioDG')
Write-Host "Unsigned APOs allowed (DisableProtectedAudioDG): $(if ($null -eq $protection) { 'not set' } else { $protection })"

Write-Host ''
Write-Host '== Devices =='
$attached = @(Get-RenderEndpoints | Where-Object { $_.EfxClsid -eq $ApoClsid })
if ($attached.Count -eq 0) { Write-Host 'Attached to no playback device' }
foreach ($endpoint in $attached) {
    Write-Host "Attached to: $($endpoint.Name)  $($endpoint.Id)  $(if ($endpoint.Active) { 'active' } else { 'not plugged in' })"
    if (@($endpoint.EfxModes) -notcontains $DefaultProcessingMode) { Write-Host '             the processing mode list is missing: run install.ps1 again' }
    if ($endpoint.SysFxDisabled) { Write-Host '             enhancements are disabled on this device, so Windows does not load the APO. Untick "Disable all enhancements" in the device properties of the Sound control panel.' }
}

Write-Host ''
Write-Host '== Level =='
$levelKey = $hklm.OpenSubKey($LevelKeyPath)
$level = if ($null -ne $levelKey) { $levelKey.GetValue($LevelValueName) } else { $null }
if ($null -eq $levelKey) { Write-Host "HKLM\$LevelKeyPath does not exist" }
elseif ($null -eq $level) { Write-Host 'No level set: the APO outputs silence' }
elseif ($levelKey.GetValueKind($LevelValueName) -ne [Microsoft.Win32.RegistryValueKind]::DWord -or (ConvertTo-UInt32 $level) -gt $MaxAttenuationCentiDb) { Write-Host "Invalid level ($level): the APO outputs silence" }
else { Write-Host "Level: $(Format-Level $level)" }

Write-Host ''
Write-Host '== Reported by the APO from inside the audio engine =='
$status = $hklm.OpenSubKey($StatusKeyPath)
if ($null -eq $status -or $status.ValueCount -eq 0) {
    Write-Host 'Nothing. Either the audio engine has not created the APO yet (it only does so once something plays on the device), or the APO could not write its status. The section below tells which, when run elevated.'
}
else {
    $applied = $status.GetValue('AppliedCentiDb')
    $appliedText = if ($null -eq $applied) { 'never' } elseif ((ConvertTo-UInt32 $applied) -eq $LevelUnreadable) { 'none readable, outputting silence' } else { Format-Level $applied }
    Write-Host "Last created:          $(Format-FileTime $status.GetValue('LastCreated'))"
    Write-Host "Input format check:    $(Format-Result $status.GetValue('LastInputFormatResult'))"
    Write-Host "Output format check:   $(Format-Result $status.GetValue('LastOutputFormatResult'))"
    Write-Host "Last stream start:     $(Format-FileTime $status.GetValue('LastLock'))  result $(Format-Result $status.GetValue('LastLockResult'))"
    Write-Host "Stream format:         $($status.GetValue('Channels')) channels, $($status.GetValue('FramesPerSecond')) Hz"
    Write-Host "Level last applied:    $appliedText"
}

Write-Host ''
Write-Host '== Audio engine process =='
$engines = @(Get-Process | Where-Object { $_.ProcessName -eq 'audiodg' })
if ($engines.Count -eq 0) { Write-Host 'audiodg.exe is not running' }
elseif (-not (Test-Elevated)) { Write-Host 'audiodg.exe is running. Run this script elevated to see whether it has the APO loaded.' }
else {
    $loaded = @($engines | ForEach-Object { $_.Modules } | Where-Object { $_.ModuleName -eq $ApoDllName })
    Write-Host "audiodg.exe has the APO loaded: $(if ($loaded.Count -gt 0) { "yes ($($loaded[0].FileName))" } else { 'no' })"
}
