# Shared by install.ps1, uninstall.ps1, status.ps1 and set-level.ps1 (dot-sourced).
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

if (-not [Environment]::Is64BitProcess) { throw 'Run this from 64-bit PowerShell: the audio engine reads the 64-bit registry and the 64-bit Program Files.' }

$ApoClsid = '{8CE37A73-AC98-42D4-8866-86A3EC8FDDC7}' # must match CLSID_AudioLoweringApo in apo.cpp
$ApoDllName = 'audio-lowering-apo.dll'
$InstallDir = Join-Path $env:ProgramFiles 'AudioLowering' # writable by administrators only, unlike the build folder: the audio engine must not load a DLL that any program could replace
$LevelKeyPath = 'SOFTWARE\AudioLowering'
$LevelValueName = 'AttenuationCentiDb'
$StatusKeyPath = 'SOFTWARE\AudioLowering\Status'
$MaxAttenuationCentiDb = 12000
$LevelUnreadable = 4294967295 # what the APO reports in Status\AppliedCentiDb when it could not read a valid level
$ClassKeyPath = "SOFTWARE\Classes\CLSID\$ApoClsid"
$ApoKeyPath = "SOFTWARE\Classes\AudioEngine\AudioProcessingObjects\$ApoClsid"
$RenderKeyPath = 'SOFTWARE\Microsoft\Windows\CurrentVersion\MMDevices\Audio\Render'
$AudioKeyPath = 'SOFTWARE\Microsoft\Windows\CurrentVersion\Audio'
$EfxClsidValueName = '{d04e05a6-594b-4fb6-a80d-01af5eed7d1d},7'     # PKEY_FX_EndpointEffectClsid
$EfxModesValueName = '{d3993a3f-99c2-4402-b5ec-a92a0367664b},7'     # PKEY_EFX_ProcessingModes_Supported_For_Streaming
$DefaultProcessingMode = '{C18E2F7E-933D-4965-B7D1-1EEF228D2AF3}'   # AUDIO_SIGNALPROCESSINGMODE_DEFAULT, the only mode an endpoint effect may list
$DisableSysFxValueName = '{1da5d803-d492-4edd-8c23-e0c0ffee7f0e},5' # PKEY_AudioEndpoint_Disable_SysFx
$DeviceDescValueName = '{a45c254e-df1c-4efd-8020-67d146a850e0},2'   # PKEY_Device_DeviceDesc, for example "Headphones"
$InterfaceNameValueName = '{b3f8fa53-0004-438e-9003-51a46e139bfc},6' # PKEY_DeviceInterface_FriendlyName, for example "KT USB Audio"

function Open-Hklm {
    [Microsoft.Win32.RegistryKey]::OpenBaseKey([Microsoft.Win32.RegistryHive]::LocalMachine, [Microsoft.Win32.RegistryView]::Registry64)
}

# Opens an existing HKLM key with exactly the given rights, or returns $null if it does not exist.
function Open-HklmKey([string]$Path, [string]$Rights) {
    (Open-Hklm).OpenSubKey($Path, [Microsoft.Win32.RegistryKeyPermissionCheck]::ReadWriteSubTree, [Security.AccessControl.RegistryRights]$Rights)
}

function Test-Elevated {
    $principal = New-Object Security.Principal.WindowsPrincipal ([Security.Principal.WindowsIdentity]::GetCurrent())
    $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

# The registry API hands DWORD values back as signed 32-bit integers. This gives the unsigned value that was actually stored.
function ConvertTo-UInt32([int]$Value) {
    [BitConverter]::ToUInt32([BitConverter]::GetBytes($Value), 0)
}

function Format-Level([long]$CentiDb) {
    if ($CentiDb -eq 0) { return '0 dB (no attenuation)' }
    '-{0} dB' -f ($CentiDb / 100).ToString([Globalization.CultureInfo]::InvariantCulture)
}

# Every playback endpoint Windows knows about, plugged in or not, with what this project cares about.
function Get-RenderEndpoints {
    $render = (Open-Hklm).OpenSubKey($RenderKeyPath)
    if ($null -eq $render) { throw "Registry key HKLM\$RenderKeyPath not found" }
    foreach ($id in $render.GetSubKeyNames()) {
        $endpoint = $render.OpenSubKey($id)
        $properties = $endpoint.OpenSubKey('Properties')
        $fx = $endpoint.OpenSubKey('FxProperties')
        $name = '<unnamed>'
        $sysFxDisabled = $false
        if ($null -ne $properties) {
            $name = '{0} ({1})' -f $properties.GetValue($DeviceDescValueName), $properties.GetValue($InterfaceNameValueName)
            $sysFxDisabled = $properties.GetValue($DisableSysFxValueName) -eq 1
        }
        $efxClsid = $null
        $efxModes = $null
        if ($null -ne $fx) {
            $efxClsid = $fx.GetValue($EfxClsidValueName)
            $efxModes = $fx.GetValue($EfxModesValueName)
            $sysFxDisabled = $sysFxDisabled -or ($fx.GetValue($DisableSysFxValueName) -eq 1)
        }
        [pscustomobject]@{
            Id              = $id
            Name            = $name
            Active          = $endpoint.GetValue('DeviceState') -eq 1
            HasFxProperties = $null -ne $fx
            EfxClsid        = $efxClsid
            EfxModes        = $efxModes
            SysFxDisabled   = $sysFxDisabled
        }
    }
}

# The one active playback endpoint whose name contains $Filter. Anything other than exactly one match is an error.
function Get-TargetEndpoint([string]$Filter) {
    $active = @(Get-RenderEndpoints | Where-Object { $_.Active })
    $matching = @($active | Where-Object { $_.Name.IndexOf($Filter, [StringComparison]::OrdinalIgnoreCase) -ge 0 })
    if ($matching.Count -ne 1) {
        $names = ($active | ForEach-Object { "  $($_.Name)" }) -join "`n"
        throw "Expected exactly one active playback device whose name contains `"$Filter`", found $($matching.Count). Active playback devices:`n$names"
    }
    $matching[0]
}

# The audio engine process holds the APO DLL open. It goes away shortly after the Windows Audio service stops.
function Wait-AudioEngineExit {
    $deadline = (Get-Date).AddSeconds(15)
    while (@(Get-Process | Where-Object { $_.ProcessName -eq 'audiodg' }).Count -gt 0) {
        if ((Get-Date) -gt $deadline) { throw 'audiodg.exe is still running 15 seconds after the Windows Audio service was stopped' }
        Start-Sleep -Milliseconds 200
    }
}
