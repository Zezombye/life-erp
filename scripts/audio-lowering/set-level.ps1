<#
.SYNOPSIS
Sets how much the audio-lowering APO attenuates, in dB, or shows the current level when called without a value. Takes effect within about 10 ms, no restart.

.DESCRIPTION
The APO can only attenuate, so the sign does not matter: 20 and -20 both mean 20 dB quieter. 0 removes the attenuation.

.EXAMPLE
.\set-level.ps1 20
#>
param([Parameter(Position = 0)][string]$Decibels)

. "$PSScriptRoot\common.ps1"

if (-not $Decibels) {
    $key = (Open-Hklm).OpenSubKey($LevelKeyPath)
    if ($null -eq $key) { throw "HKLM\$LevelKeyPath not found: the APO is not installed" }
    $current = $key.GetValue($LevelValueName)
    if ($null -eq $current) { throw "HKLM\$LevelKeyPath has no $LevelValueName value: the APO outputs silence until a level is set" }
    Write-Host "Level: $(Format-Level $current)"
    return
}

$value = 0.0
$parsed = [double]::TryParse($Decibels.Replace(',', '.'), [Globalization.NumberStyles]::Float, [Globalization.CultureInfo]::InvariantCulture, [ref]$value)
if (-not $parsed -or [double]::IsNaN($value) -or [double]::IsInfinity($value)) { throw "`"$Decibels`" is not a number of dB" }
$centiDb = [long][math]::Round([math]::Abs($value) * 100)
if ($centiDb -gt $MaxAttenuationCentiDb) { throw "$Decibels dB is beyond the supported maximum attenuation of $($MaxAttenuationCentiDb / 100) dB" }

$key = Open-HklmKey $LevelKeyPath 'QueryValues, SetValue'
if ($null -eq $key) { throw "HKLM\$LevelKeyPath not found: the APO is not installed" }
$key.SetValue($LevelValueName, [int]$centiDb, [Microsoft.Win32.RegistryValueKind]::DWord)
Write-Host "Level: $(Format-Level $centiDb)"
