#Requires AutoHotkey v2.0
#SingleInstance Force
;#NoTrayIcon

global isOSDActive := false
global TaskbarOffsetX := 900 ; Adjust this if it overlaps your tray icons

; ─── 1. INITIALIZE AUDIO ENDPOINTS ───
global headphonesDevice := ""
global speakersDevice := ""

List := EnumAudioEndpoints()
for Device in List {
    if (Device["Name"] = "Headphones (High Definition Audio Device)") {
        headphonesDevice := Device["ID"]
    } else if (Device["Name"] = "Speakers (High Definition Audio Device)") {
        speakersDevice := Device["ID"]
    }
}

; ─── 2. CREATE THE COMBINED GUI ───
global MyGui := Gui("-Caption +ToolWindow +LastFound")
MyGui.BackColor := "333333"
MyGui.SetFont("cWhite s11", "Consolas")

; Device Toggle Button (Status Icon)
global deviceIcon := MyGui.AddText("x5 y5 w25 h20 Center BackgroundTrans", "🔊")
deviceIcon.OnEvent("Click", SwitchDevice)

; Modern Volume Bar (Progress Control) & Text
MyGui.SetFont("s8")
global volProgress := MyGui.AddProgress("x+5 y12 w100 h6 c0078D7 Background222222", 50)
MyGui.SetFont("s11")
global volText := MyGui.AddText("x+10 y5 w55 h20 BackgroundTrans", "100.00")

; Embed immediately into taskbar
HideOSD()

; ─── 4. HOTKEYS ───
$Volume_Up:: ChangeVolume("Up")
$Volume_Down:: ChangeVolume("Down")
$Volume_Mute:: ChangeVolume("Mute")

F15:: {
    if (headphonesDevice != "") {
        SetDefaultEndpoint(headphonesDevice)
        deviceIcon.Value := "🎧"
        ShowOSD(SoundGetVolume())
        ToolTip("Son sur casque")
        SetTimer () => ToolTip(), -2000
    }
}

F16:: {
    if (speakersDevice != "") {
        SetDefaultEndpoint(speakersDevice)
        deviceIcon.Value := "🔊"
        ShowOSD(SoundGetVolume())
        ToolTip("Son sur enceintes")
        SetTimer () => ToolTip(), -2000
    }
}

; ==========================================
;   VOLUME & OSD LOGIC
; ==========================================

ChangeVolume(Direction) {
    current := SoundGetVolume()
    increment := 1.10

    if (Direction = "Up") {
        new_vol := current * increment
        if (new_vol < 0.1)
            new_vol := 0.1
    } else if (Direction = "Down") {
        new_vol := current / increment
    } else if (Direction = "Mute") {
        SoundSetMute(-1)
        new_vol := current
    }

    if (Direction != "Mute") {
        if (new_vol > 100.0)
            new_vol := 100.0
        else if (new_vol < 0.01)
            new_vol := 0.0
        SoundSetVolume(new_vol)
    }

    ShowOSD(new_vol)
}

ShowOSD(vol) {
    global isOSDActive, TaskbarOffsetX

    isMuted := SoundGetMute()
    if (isMuted) {
        volText.Value := "  🔇"
        volProgress.Value := 0
    } else {
        volText.Value := Format("{:.2f}", vol)
        volProgress.Value := vol
    }

    ; Pop out of Taskbar to show over full-screen applications temporarily
    if (!isOSDActive) {
        isOSDActive := true
        DllCall("SetParent", "ptr", MyGui.Hwnd, "ptr", 0) ; Detach from Taskbar
        MyGui.Opt("+AlwaysOnTop")

        WinGetPos(&tX, &tY, &tW, &tH, "ahk_class Shell_TrayWnd")
        MyGui.Show("x" (tX + TaskbarOffsetX) " y" (tY + 5) " w390 h25 NoActivate")
        WinMoveTop(MyGui.Hwnd)
    }

    ; Re-embed in Taskbar automatically after 2000 milliseconds
    SetTimer(HideOSD, -2000)
}

HideOSD() {
    global isOSDActive, TaskbarOffsetX
    isOSDActive := false
    MyGui.Opt("-AlwaysOnTop")
    taskbarHwnd := WinExist("ahk_class Shell_TrayWnd")
    DllCall("SetParent", "ptr", MyGui.Hwnd, "ptr", taskbarHwnd)
    ; Note: Coordinates are now relative to the taskbar because of SetParent
    MyGui.Show("x" TaskbarOffsetX " y5 w390 h25 NoActivate")
}

; ==========================================
;   AUDIO TOGGLE LOGIC
; ==========================================

UpdateDeviceIcon() {
    currentId := GetCurrentDefaultAudioDevice()
    if (currentId = headphonesDevice)
        deviceIcon.Value := "🎧"
    else if (currentId = speakersDevice)
        deviceIcon.Value := "🔊"
    else
        deviceIcon.Value := "🔊"
}

SwitchDevice(*) {
    currentId := GetCurrentDefaultAudioDevice()
    if (currentId = headphonesDevice && speakersDevice != "") {
        SetDefaultEndpoint(speakersDevice)
        deviceIcon.Value := "🔊"
    } else if (headphonesDevice != "") {
        SetDefaultEndpoint(headphonesDevice)
        deviceIcon.Value := "🎧"
    }
    ShowOSD(SoundGetVolume())
}

; ==========================================
;   CORE AUDIO API WRAPPERS
; ==========================================

GetCurrentDefaultAudioDevice() {
    IMMDeviceEnumerator := ComObject("{BCDE0395-E52F-467C-8E3D-C4579291692E}", "{A95664D2-9614-4F35-A746-DE8DB63617E6}"
    )
    ComCall(4, IMMDeviceEnumerator, "UInt", 0, "UInt", 0, "UPtrP", &IMMDevice := 0)
    ComCall(5, IMMDevice, "PtrP", &pBuffer := 0)
    deviceId := StrGet(pBuffer)
    DllCall("Ole32.dll\CoTaskMemFree", "UPtr", pBuffer)
    return deviceId
}

EnumAudioEndpoints(DataFlow := 2, StateMask := 1) {
    List := []
    IMMDeviceEnumerator := ComObject("{BCDE0395-E52F-467C-8E3D-C4579291692E}", "{A95664D2-9614-4F35-A746-DE8DB63617E6}"
    )
    ComCall(3, IMMDeviceEnumerator, "UInt", DataFlow, "UInt", StateMask, "UPtrP", &IMMDeviceCollection := 0)
    ComCall(3, IMMDeviceCollection, "UIntP", &DevCount := 0)
    loop DevCount {
        List.Push(Device := Map())
        ComCall(4, IMMDeviceCollection, "UInt", A_Index - 1, "UPtrP", &IMMDevice := 0)
        ComCall(5, IMMDevice, "PtrP", &pBuffer := 0)
        Device["ID"] := StrGet(pBuffer)
        DllCall("Ole32.dll\CoTaskMemFree", "UPtr", pBuffer)
        ComCall(4, IMMDevice, "UInt", 0x00000000, "UPtrP", &IPropertyStore := 0)
        Device["Name"] := GetDeviceProp(IPropertyStore, "{A45C254E-DF1C-4EFD-8020-67D146A850E0}", 14)
        ObjRelease(IPropertyStore)
        ObjRelease(IMMDevice)
    }
    ObjRelease(IMMDeviceCollection)
    return List
}

SetDefaultEndpoint(DeviceID, Role := 3) {
    IPolicyConfig := ComObject("{870AF99C-171D-4F9E-AF0D-E63Df40c2BC9}", "{F8679F50-850A-41CF-9C72-430F290290C8}")
    if (Role & 0x1)
        ComCall(13, IPolicyConfig, "Str", DeviceID, "Int", 0)
    if (Role & 0x2)
        ComCall(13, IPolicyConfig, "Str", DeviceID, "Int", 2)
}

InitDeviceProp(clsid, n) {
    clsid := CLSIDFromString(clsid, Buffer(16 + 4))
    NumPut("Int", n, clsid, 16)
    return clsid
}

GetDeviceProp(ptr, clsid, n) {
    ComCall(5, ptr, "Ptr", InitDeviceProp(clsid, n), "Ptr", pvar := PropVariant())
    return String(pvar)
}

CLSIDFromString(Str, Buffer := 0) {
    if (!Buffer)
        Buffer := Buffer(16)
    DllCall("Ole32\CLSIDFromString", "Str", Str, "Ptr", Buffer, "HRESULT")
    return Buffer
}

class PropVariant {
    __New() {
        this.buffer := Buffer(A_PtrSize == 4 ? 16 : 24)
        this.ptr := this.buffer.ptr
        this.size := this.buffer.size
    }
    __Delete() {
        DllCall("Ole32\PropVariantClear", "Ptr", this.ptr, "HRESULT")
    }
    ToString() {
        return StrGet(NumGet(this.ptr, 8, "UPtr"))
    }
}
