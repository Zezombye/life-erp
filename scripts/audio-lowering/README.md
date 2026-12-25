# audio-lowering

Makes a playback device quieter than its hardware volume floor allows.

Some USB DACs stop attenuating at a fixed level (the "KT USB Audio" dongle stops at -50 dB), so even the lowest system volume is too loud for sensitive headphones. This project is an audio processing object (APO): a small DLL that Windows loads into its audio engine (`audiodg.exe`) as the device's endpoint effect, the last processing step before the audio reaches the driver. It multiplies everything by a gain between 0 and 1. The attenuation adds to the hardware volume: -50 dB of hardware volume and 20 dB of attenuation give -70 dB. It adds no latency.

## Files

| File | Role |
| --- | --- |
| `apo.cpp`, `apo.def` | The APO. |
| `build.bat` | Compiles it into `build\audio-lowering-apo.dll`. Needs Visual Studio with the x64 C++ tools. Only compiles. |
| `install.ps1` | Installs the APO on one device. Needs elevation. |
| `uninstall.ps1` | Removes it everywhere. Needs elevation. |
| `set-level.ps1` | Sets or shows the attenuation. No elevation. |
| `status.ps1` | Shows what is installed and what the APO last reported. Changes nothing. |
| `common.ps1` | Shared by the scripts. |

## Use

Run the scripts from 64-bit PowerShell. If script execution is restricted, start them with `powershell -ExecutionPolicy Bypass -File <script>`.

```
build.bat
.\install.ps1              elevated; restarts the Windows Audio service, all sound stops for a moment
.\status.ps1               elevated to also see whether audiodg.exe has the DLL loaded
.\set-level.ps1 20         20 dB quieter, effective within about 10 ms
.\set-level.ps1 0          no attenuation
.\set-level.ps1            show the current level
.\uninstall.ps1            elevated
```

`install.ps1` takes `-Device <part of the device name>` (default `KT USB Audio`) and `-LevelUser <account>` (the account allowed to change the level, default: the one running the script). A first install leaves the level at 0 dB, so it changes nothing audible.

The level is the DWORD `AttenuationCentiDb` under `HKLM\SOFTWARE\AudioLowering`, in hundredths of a dB (2000 is 20 dB quieter, the maximum is 12000). Anything that writes that value changes the level, in the 64-bit view of the registry. From AutoHotkey v2:

```
SetRegView 64
RegWrite 2000, "REG_DWORD", "HKLM\SOFTWARE\AudioLowering", "AttenuationCentiDb"
```

## What install.ps1 changes

- Copies the DLL to `C:\Program Files\AudioLowering`, which only administrators can write to. The audio engine must not load a DLL from a folder that any program could modify.
- Registers the COM class and the APO under `HKLM\SOFTWARE\Classes`.
- Creates `HKLM\SOFTWARE\AudioLowering`, lets the level user write the level there, and lets the audio engine's account (LOCAL SERVICE) write its status to the `Status` subkey.
- Sets the device's endpoint effect (two values in its `FxProperties` registry key) to the APO. It refuses to replace another endpoint effect. The effects already on the device (Windows' own enhancements) are left alone.
- With `-AllowUnsignedApo` only: sets `DisableProtectedAudioDG=1`, which lets the audio engine load unsigned APOs. Try without it first.

## What it can do to your volume

- The gain never exceeds 1: the APO cannot make anything louder than it would be without it, and it has no access to the device volume.
- If the level is missing or invalid, the APO outputs silence rather than passing the audio through.
- A level change glides over one buffer, and every stream start fades in from silence.

The thing to keep in mind is the opposite direction. If you raise the device volume to compensate for the attenuation, whatever bypasses the APO plays that much louder:

- an application that opens the device in exclusive mode (to rule this out, untick "Allow applications to take exclusive control of this device" in the device's Advanced properties);
- the device after the APO is uninstalled, or after Windows disabled its enhancements;
- the same dongle on another USB port, which Windows may treat as a new device without the APO (run `install.ps1` again).

## If it does not work

Run `status.ps1` elevated after playing something on the device.

- "audiodg.exe has the APO loaded: no" and nothing reported by the APO: Windows did not load the DLL. Run `install.ps1 -AllowUnsignedApo`.
- "enhancements are disabled on this device": Windows turns them off after an effect failed to load ten times. Untick "Disable all enhancements" in the device properties of the Sound control panel.
- A format check or stream start that is not "accepted": the APO refused the audio format, the hexadecimal code says why.
- No sound at all: the level is missing or invalid, see the Level section of the output.
