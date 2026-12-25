// audio-lowering APO: an endpoint-effect audio processing object (EFX APO). Windows loads it into its audio engine (audiodg.exe)
// and hands it everything that is about to be sent to one playback device. It multiplies the samples by a gain between 0 and 1,
// which makes the device quieter than its hardware volume floor allows.
//
// Safety, by construction:
// - The gain never exceeds 1, so this APO cannot make anything louder than it would be without it. It cannot touch the device's volume.
// - The level comes from HKLM\SOFTWARE\AudioLowering, value AttenuationCentiDb (hundredths of a dB of attenuation, 0 to 12000).
//   If that value is missing, of the wrong type or out of range, the APO outputs silence: when in doubt it errs on the quiet side.
// - A level change is ramped over one buffer (about 10 ms) and every stream start fades in from silence, so there is no click and no burst at an old level.

#include <windows.h>
#include <audioenginebaseapo.h>
#include <baseaudioprocessingobject.h>

#include <atomic>
#include <cmath>
#include <cstdio>
#include <cstring>
#include <new>

namespace {

// {8CE37A73-AC98-42D4-8866-86A3EC8FDDC7}. common.ps1 carries the same value for the install scripts.
const CLSID CLSID_AudioLoweringApo = {0x8ce37a73, 0xac98, 0x42d4, {0x88, 0x66, 0x86, 0xa3, 0xec, 0x8f, 0xdd, 0xc7}};

const wchar_t* const LEVEL_KEY = L"SOFTWARE\\AudioLowering";
const wchar_t* const LEVEL_VALUE = L"AttenuationCentiDb";
const wchar_t* const STATUS_KEY = L"SOFTWARE\\AudioLowering\\Status";
const DWORD MAX_ATTENUATION_CENTI_DB = 12000;
const DWORD LEVEL_UNREADABLE = 0xFFFFFFFF;

HMODULE g_module = nullptr;
std::atomic<long> g_liveObjects{0}; // APO instances plus class factory locks, for DllCanUnloadNow

// ---- Status breadcrumbs ----
// status.ps1 reads these: they are the only window into what happens inside audiodg.exe. A breadcrumb that cannot be written
// must not disturb the audio, so that failure only goes to the debugger output.

void reportStatus(const wchar_t* name, DWORD type, const void* data, DWORD size) {
    LSTATUS status = RegSetKeyValueW(HKEY_LOCAL_MACHINE, STATUS_KEY, name, type, data, size);
    if (status != ERROR_SUCCESS) OutputDebugStringW(L"audio-lowering APO: could not write a status value under HKLM\\SOFTWARE\\AudioLowering\\Status\n");
}

void reportDword(const wchar_t* name, DWORD value) {
    reportStatus(name, REG_DWORD, &value, sizeof(value));
}

void reportNow(const wchar_t* name) {
    FILETIME now;
    GetSystemTimeAsFileTime(&now);
    ULONGLONG ticks = (static_cast<ULONGLONG>(now.dwHighDateTime) << 32) | now.dwLowDateTime;
    reportStatus(name, REG_QWORD, &ticks, sizeof(ticks));
}

// ---- Level ----

DWORD readLevel(HKEY key) {
    DWORD centiDb = 0;
    DWORD size = sizeof(centiDb);
    LSTATUS status = RegGetValueW(key, nullptr, LEVEL_VALUE, RRF_RT_REG_DWORD, nullptr, &centiDb, &size);
    if (status != ERROR_SUCCESS || centiDb > MAX_ATTENUATION_CENTI_DB) return LEVEL_UNREADABLE;
    return centiDb;
}

// Linear gain for a level: in (0, 1] for a valid level, 0 (silence) for an unreadable one.
float gainFromLevel(DWORD centiDb) {
    if (centiDb == LEVEL_UNREADABLE) return 0.0f;
    return static_cast<float>(std::pow(10.0, -static_cast<double>(centiDb) / 2000.0));
}

// Keeps a gain in sync with the level in the registry, from a background thread, between start() and stop().
class LevelWatcher {
public:
    explicit LevelWatcher(std::atomic<float>& gain) : m_gain(gain) {}
    ~LevelWatcher() { stop(); }
    LevelWatcher(const LevelWatcher&) = delete;
    LevelWatcher& operator=(const LevelWatcher&) = delete;

    // Reads the level before returning, so the gain is right from the very first buffer.
    void start() {
        stop();
        LSTATUS status = RegOpenKeyExW(HKEY_LOCAL_MACHINE, LEVEL_KEY, 0, KEY_QUERY_VALUE | KEY_NOTIFY, &m_key);
        if (status != ERROR_SUCCESS) m_key = nullptr;
        apply();
        if (m_key == nullptr) return; // nothing to follow: the gain stays at silence until the next start

        m_stopEvent = CreateEventW(nullptr, TRUE, FALSE, nullptr);
        m_changeEvent = CreateEventW(nullptr, FALSE, FALSE, nullptr);
        if (m_stopEvent != nullptr && m_changeEvent != nullptr) m_thread = CreateThread(nullptr, 0, threadMain, this, 0, nullptr);
        // Without a thread the level that was just read stays in force, it only stops following changes.
        if (m_thread == nullptr) OutputDebugStringW(L"audio-lowering APO: could not start the level watcher, the level will not follow changes until the next stream start\n");
    }

    void stop() {
        if (m_thread != nullptr) {
            SetEvent(m_stopEvent);
            WaitForSingleObject(m_thread, INFINITE);
            CloseHandle(m_thread);
            m_thread = nullptr;
        }
        if (m_changeEvent != nullptr) {
            CloseHandle(m_changeEvent);
            m_changeEvent = nullptr;
        }
        if (m_stopEvent != nullptr) {
            CloseHandle(m_stopEvent);
            m_stopEvent = nullptr;
        }
        if (m_key != nullptr) {
            RegCloseKey(m_key);
            m_key = nullptr;
        }
    }

private:
    void apply() {
        DWORD level = m_key != nullptr ? readLevel(m_key) : LEVEL_UNREADABLE;
        m_gain.store(gainFromLevel(level));
        reportDword(L"AppliedCentiDb", level);
    }

    void silence() {
        m_gain.store(0.0f);
        reportDword(L"AppliedCentiDb", LEVEL_UNREADABLE);
    }

    void watch() {
        const HANDLE handles[2] = {m_stopEvent, m_changeEvent};
        for (;;) {
            // Arm the notification before reading, so that a change landing between the two is not missed.
            // Only this key is watched, not its subkeys, so the status breadcrumbs written above do not wake this loop.
            LSTATUS status = RegNotifyChangeKeyValue(m_key, FALSE, REG_NOTIFY_CHANGE_LAST_SET, m_changeEvent, TRUE);
            if (status != ERROR_SUCCESS) {
                silence(); // the key can no longer be followed (deleted, most likely), and no level means silence
                return;
            }
            apply();
            DWORD wait = WaitForMultipleObjects(2, handles, FALSE, INFINITE);
            if (wait == WAIT_OBJECT_0) return; // stop requested
            if (wait != WAIT_OBJECT_0 + 1) {
                silence();
                return;
            }
        }
    }

    static DWORD WINAPI threadMain(void* context) {
        static_cast<LevelWatcher*>(context)->watch();
        return 0;
    }

    std::atomic<float>& m_gain;
    HKEY m_key = nullptr;
    HANDLE m_stopEvent = nullptr;
    HANDLE m_changeEvent = nullptr;
    HANDLE m_thread = nullptr;
};

// ---- The APO ----

// IUnknown as seen by an aggregating outer object. Same vtable layout as IUnknown, so a pointer to it doubles as the inner IUnknown.
struct INonDelegatingUnknown {
    virtual HRESULT STDMETHODCALLTYPE NonDelegatingQueryInterface(REFIID iid, void** object) = 0;
    virtual ULONG STDMETHODCALLTYPE NonDelegatingAddRef() = 0;
    virtual ULONG STDMETHODCALLTYPE NonDelegatingRelease() = 0;
};

// Fills `format` and succeeds only for 32-bit float audio, the one sample type APOProcess understands.
HRESULT describeFloat32(IAudioMediaType* type, UNCOMPRESSEDAUDIOFORMAT* format) {
    if (type == nullptr) return E_POINTER;
    HRESULT hr = type->GetUncompressedAudioFormat(format);
    if (FAILED(hr)) return hr;
    bool isFloat32 = format->guidFormatType == KSDATAFORMAT_SUBTYPE_IEEE_FLOAT && format->dwBytesPerSampleContainer == 4 && format->dwValidBitsPerSample == 32;
    return isFloat32 && format->dwSamplesPerFrame > 0 ? S_OK : APOERR_FORMAT_NOT_SUPPORTED;
}

// Format negotiation, the same way for inputs and outputs: a gain works on any 32-bit float format, as long as what comes out
// has the shape of what goes in. `opposite` is the format already settled for the other side, if any.
// S_OK: `requested` is fine. S_FALSE: it is not, `supported` is the format to use instead. APOERR_FORMAT_NOT_SUPPORTED: no usable format.
HRESULT negotiateFormat(IAudioMediaType* opposite, IAudioMediaType* requested, IAudioMediaType** supported) {
    if (requested == nullptr) return E_POINTER;
    UNCOMPRESSEDAUDIOFORMAT requestedFormat = {};
    bool requestedUsable = SUCCEEDED(describeFloat32(requested, &requestedFormat));

    IAudioMediaType* answer = requested;
    if (opposite != nullptr) {
        UNCOMPRESSEDAUDIOFORMAT oppositeFormat = {};
        if (FAILED(describeFloat32(opposite, &oppositeFormat))) return APOERR_FORMAT_NOT_SUPPORTED;
        bool sameShape = requestedUsable && requestedFormat.dwSamplesPerFrame == oppositeFormat.dwSamplesPerFrame && requestedFormat.fFramesPerSecond == oppositeFormat.fFramesPerSecond;
        if (!sameShape) answer = opposite;
    } else if (!requestedUsable) {
        return APOERR_FORMAT_NOT_SUPPORTED;
    }

    if (supported != nullptr) {
        answer->AddRef();
        *supported = answer;
    }
    return answer == requested ? S_OK : S_FALSE;
}

class GainApo final : public CBaseAudioProcessingObject, public IAudioSystemEffects2, public INonDelegatingUnknown {
public:
    static const CRegAPOProperties<1> s_registration;

    explicit GainApo(IUnknown* outer) : CBaseAudioProcessingObject(s_registration) {
        m_outer = outer != nullptr ? outer : reinterpret_cast<IUnknown*>(static_cast<INonDelegatingUnknown*>(this));
        g_liveObjects++;
        reportNow(L"LastCreated");
    }

    virtual ~GainApo() {
        m_watcher.stop();
        g_liveObjects--;
    }

    // IUnknown: everything goes to the outer object when aggregated, and to the non-delegating methods below otherwise.
    STDMETHODIMP QueryInterface(REFIID iid, void** object) override { return m_outer->QueryInterface(iid, object); }
    STDMETHODIMP_(ULONG) AddRef() override { return m_outer->AddRef(); }
    STDMETHODIMP_(ULONG) Release() override { return m_outer->Release(); }

    STDMETHODIMP NonDelegatingQueryInterface(REFIID iid, void** object) override {
        if (object == nullptr) return E_POINTER;
        *object = nullptr;
        if (iid == __uuidof(IUnknown)) *object = static_cast<INonDelegatingUnknown*>(this);
        else if (iid == __uuidof(IAudioProcessingObject)) *object = static_cast<IAudioProcessingObject*>(this);
        else if (iid == __uuidof(IAudioProcessingObjectRT)) *object = static_cast<IAudioProcessingObjectRT*>(this);
        else if (iid == __uuidof(IAudioProcessingObjectConfiguration)) *object = static_cast<IAudioProcessingObjectConfiguration*>(this);
        else if (iid == __uuidof(IAudioSystemEffects)) *object = static_cast<IAudioSystemEffects*>(this);
        else if (iid == __uuidof(IAudioSystemEffects2)) *object = static_cast<IAudioSystemEffects2*>(this);
        else return E_NOINTERFACE;
        reinterpret_cast<IUnknown*>(*object)->AddRef();
        return S_OK;
    }

    STDMETHODIMP_(ULONG) NonDelegatingAddRef() override { return ++m_references; }

    STDMETHODIMP_(ULONG) NonDelegatingRelease() override {
        ULONG remaining = --m_references;
        if (remaining == 0) delete this;
        return remaining;
    }

    // IAudioProcessingObject. The engine passes an APOInitSystemEffects or APOInitSystemEffects2 here; this APO needs nothing from it.
    STDMETHODIMP Initialize(UINT32 cbDataSize, BYTE* pbyData) override {
        if ((pbyData == nullptr) != (cbDataSize == 0)) return E_INVALIDARG;
        if (m_bIsInitialized) return APOERR_ALREADY_INITIALIZED;
        m_bIsInitialized = true;
        return S_OK;
    }

    STDMETHODIMP IsInputFormatSupported(IAudioMediaType* pOutputFormat, IAudioMediaType* pRequestedInputFormat, IAudioMediaType** ppSupportedInputFormat) override {
        HRESULT hr = negotiateFormat(pOutputFormat, pRequestedInputFormat, ppSupportedInputFormat);
        reportDword(L"LastInputFormatResult", static_cast<DWORD>(hr));
        return hr;
    }

    STDMETHODIMP IsOutputFormatSupported(IAudioMediaType* pInputFormat, IAudioMediaType* pRequestedOutputFormat, IAudioMediaType** ppSupportedOutputFormat) override {
        HRESULT hr = negotiateFormat(pInputFormat, pRequestedOutputFormat, ppSupportedOutputFormat);
        reportDword(L"LastOutputFormatResult", static_cast<DWORD>(hr));
        return hr;
    }

    // IAudioProcessingObjectConfiguration
    STDMETHODIMP LockForProcess(UINT32 u32NumInputConnections, APO_CONNECTION_DESCRIPTOR** ppInputConnections, UINT32 u32NumOutputConnections, APO_CONNECTION_DESCRIPTOR** ppOutputConnections) override {
        HRESULT hr = CBaseAudioProcessingObject::LockForProcess(u32NumInputConnections, ppInputConnections, u32NumOutputConnections, ppOutputConnections);
        UNCOMPRESSEDAUDIOFORMAT input = {};
        UNCOMPRESSEDAUDIOFORMAT output = {};
        if (SUCCEEDED(hr)) {
            // The base class has checked the connections against the registration flags. Check the sample type once more here:
            // treating anything else as 32-bit float would turn it into noise.
            hr = describeFloat32(ppInputConnections[0]->pFormat, &input);
            if (SUCCEEDED(hr)) hr = describeFloat32(ppOutputConnections[0]->pFormat, &output);
            if (SUCCEEDED(hr) && input.dwSamplesPerFrame != output.dwSamplesPerFrame) hr = APOERR_FORMAT_NOT_SUPPORTED;
            if (FAILED(hr)) CBaseAudioProcessingObject::UnlockForProcess();
        }
        reportDword(L"LastLockResult", static_cast<DWORD>(hr));
        if (FAILED(hr)) return hr;

        m_channels = input.dwSamplesPerFrame;
        m_currentGain = 0.0f; // fade in from silence
        m_watcher.start();
        reportDword(L"Channels", m_channels);
        reportDword(L"FramesPerSecond", static_cast<DWORD>(input.fFramesPerSecond));
        reportNow(L"LastLock");
        return hr;
    }

    STDMETHODIMP UnlockForProcess() override {
        m_watcher.stop();
        return CBaseAudioProcessingObject::UnlockForProcess();
    }

    // IAudioProcessingObjectRT
    STDMETHOD_(void, APOProcess)(UINT32 u32NumInputConnections, APO_CONNECTION_PROPERTY** ppInputConnections, UINT32 u32NumOutputConnections, APO_CONNECTION_PROPERTY** ppOutputConnections) override;

    // IAudioSystemEffects2. This APO advertises no named effect to applications.
    STDMETHODIMP GetEffectsList(LPGUID* ppEffectsIds, UINT* pcEffects, HANDLE) override {
        if (ppEffectsIds == nullptr || pcEffects == nullptr) return E_POINTER;
        *ppEffectsIds = nullptr;
        *pcEffects = 0;
        return S_OK;
    }

private:
    IUnknown* m_outer = nullptr;
    std::atomic<ULONG> m_references{1};
    std::atomic<float> m_targetGain{0.0f}; // written by the level watcher, read by the real-time thread
    LevelWatcher m_watcher{m_targetGain};
    float m_currentGain = 0.0f; // the gain reached at the end of the last buffer; real-time thread only
    UINT32 m_channels = 0;
};

#pragma warning(push)
#pragma warning(disable : 4815) // CRegAPOProperties<1> ends with a zero-length array of additional interface ids, by design of the SDK template
const CRegAPOProperties<1> GainApo::s_registration(
    CLSID_AudioLoweringApo, L"Audio Lowering APO", L"", 1, 0, __uuidof(IAudioProcessingObject),
    static_cast<APO_FLAG>(APO_FLAG_DEFAULT | APO_FLAG_INPLACE));
#pragma warning(pop)

// Runs on the audio engine's real-time thread: no blocking calls, no allocation, no registry.
#pragma AVRT_CODE_BEGIN
STDMETHODIMP_(void) GainApo::APOProcess(UINT32, APO_CONNECTION_PROPERTY** ppInputConnections, UINT32, APO_CONNECTION_PROPERTY** ppOutputConnections) {
    const APO_CONNECTION_PROPERTY* input = ppInputConnections[0];
    APO_CONNECTION_PROPERTY* output = ppOutputConnections[0];
    if (input->u32BufferFlags != BUFFER_VALID && input->u32BufferFlags != BUFFER_SILENT) return; // BUFFER_INVALID: nothing to process

    const UINT32 frames = input->u32ValidFrameCount;
    const UINT32 channels = m_channels;
    const float* in = reinterpret_cast<const float*>(input->pBuffer);
    float* out = reinterpret_cast<float*>(output->pBuffer);

    if (input->u32BufferFlags == BUFFER_SILENT) {
        memset(out, 0, static_cast<size_t>(frames) * channels * sizeof(float));
    } else {
        const float target = m_targetGain.load(std::memory_order_relaxed);
        const float start = m_currentGain;
        if (start == target) {
            const size_t samples = static_cast<size_t>(frames) * channels;
            for (size_t i = 0; i < samples; i++) out[i] = in[i] * target;
        } else if (frames > 0) {
            // Glide linearly from the previous gain to the new one over this buffer.
            const float step = (target - start) / static_cast<float>(frames);
            for (UINT32 frame = 0; frame < frames; frame++) {
                float gain = start + step * static_cast<float>(frame + 1);
                if (gain > 1.0f) gain = 1.0f; // rounding must not tip the gain over unity
                for (UINT32 channel = 0; channel < channels; channel++) *out++ = *in++ * gain;
            }
            m_currentGain = target;
        }
    }

    output->u32ValidFrameCount = frames;
    output->u32BufferFlags = input->u32BufferFlags;
}
#pragma AVRT_CODE_END

// ---- COM plumbing ----

class ClassFactory final : public IClassFactory {
public:
    STDMETHODIMP QueryInterface(REFIID iid, void** object) override {
        if (object == nullptr) return E_POINTER;
        *object = nullptr;
        if (iid != __uuidof(IUnknown) && iid != __uuidof(IClassFactory)) return E_NOINTERFACE;
        *object = static_cast<IClassFactory*>(this);
        return S_OK;
    }

    // The factory is a static object, it is never destroyed.
    STDMETHODIMP_(ULONG) AddRef() override { return 2; }
    STDMETHODIMP_(ULONG) Release() override { return 1; }

    STDMETHODIMP CreateInstance(IUnknown* outer, REFIID iid, void** object) override {
        if (object == nullptr) return E_POINTER;
        *object = nullptr;
        if (outer != nullptr && iid != __uuidof(IUnknown)) return E_NOINTERFACE; // an aggregating outer object must ask for IUnknown
        GainApo* apo = new (std::nothrow) GainApo(outer);
        if (apo == nullptr) return E_OUTOFMEMORY;
        HRESULT hr = apo->NonDelegatingQueryInterface(iid, object);
        apo->NonDelegatingRelease();
        return hr;
    }

    STDMETHODIMP LockServer(BOOL lock) override {
        if (lock) g_liveObjects++;
        else g_liveObjects--;
        return S_OK;
    }
};

ClassFactory g_classFactory;

HRESULT setRegistryString(const wchar_t* keyPath, const wchar_t* valueName, const wchar_t* text) {
    HKEY key = nullptr;
    LSTATUS status = RegCreateKeyExW(HKEY_LOCAL_MACHINE, keyPath, 0, nullptr, 0, KEY_SET_VALUE, nullptr, &key, nullptr);
    if (status != ERROR_SUCCESS) return HRESULT_FROM_WIN32(static_cast<DWORD>(status));
    status = RegSetValueExW(key, valueName, 0, REG_SZ, reinterpret_cast<const BYTE*>(text), static_cast<DWORD>((wcslen(text) + 1) * sizeof(wchar_t)));
    RegCloseKey(key);
    return HRESULT_FROM_WIN32(static_cast<DWORD>(status));
}

// "SOFTWARE\Classes\CLSID\{...}" for this APO, with an optional suffix.
HRESULT classKeyPath(const wchar_t* suffix, wchar_t* path, size_t pathLength) {
    wchar_t clsid[39];
    if (StringFromGUID2(CLSID_AudioLoweringApo, clsid, _countof(clsid)) == 0) return E_UNEXPECTED;
    return swprintf_s(path, pathLength, L"SOFTWARE\\Classes\\CLSID\\%ls%ls", clsid, suffix) < 0 ? E_UNEXPECTED : S_OK;
}

} // namespace

// CBaseAudioProcessingObject's own format negotiation builds media types with this SDK helper. Its real implementation lives in
// audiomediatypecrt.lib, which cannot be linked without ATL. GainApo overrides both negotiation methods, so the base class code
// that calls this helper is never reached: this definition is only here for the linker, and says so if it is ever called.
STDAPI CreateAudioMediaTypeFromUncompressedAudioFormat(const UNCOMPRESSEDAUDIOFORMAT*, IAudioMediaType** ppIAudioMediaType) {
    if (ppIAudioMediaType != nullptr) *ppIAudioMediaType = nullptr;
    return E_NOTIMPL;
}

BOOL WINAPI DllMain(HINSTANCE module, DWORD reason, LPVOID) {
    if (reason == DLL_PROCESS_ATTACH) g_module = module;
    return TRUE;
}

STDAPI DllCanUnloadNow() {
    return g_liveObjects == 0 ? S_OK : S_FALSE;
}

STDAPI DllGetClassObject(REFCLSID clsid, REFIID iid, LPVOID* object) {
    if (object == nullptr) return E_POINTER;
    *object = nullptr;
    if (clsid != CLSID_AudioLoweringApo) return CLASS_E_CLASSNOTAVAILABLE;
    return g_classFactory.QueryInterface(iid, object);
}

// Registers the COM class machine-wide (the audio engine runs as LOCAL SERVICE, a per-user registration would be invisible to it) and declares it as an APO.
STDAPI DllRegisterServer() {
    wchar_t modulePath[MAX_PATH];
    DWORD length = GetModuleFileNameW(g_module, modulePath, _countof(modulePath));
    if (length == 0) return HRESULT_FROM_WIN32(GetLastError());
    if (length == _countof(modulePath)) return HRESULT_FROM_WIN32(ERROR_INSUFFICIENT_BUFFER);

    wchar_t classKey[128];
    wchar_t serverKey[128];
    HRESULT hr = classKeyPath(L"", classKey, _countof(classKey));
    if (SUCCEEDED(hr)) hr = classKeyPath(L"\\InprocServer32", serverKey, _countof(serverKey));
    if (SUCCEEDED(hr)) hr = setRegistryString(classKey, nullptr, L"Audio Lowering APO");
    if (SUCCEEDED(hr)) hr = setRegistryString(serverKey, nullptr, modulePath);
    if (SUCCEEDED(hr)) hr = setRegistryString(serverKey, L"ThreadingModel", L"Both");
    if (SUCCEEDED(hr)) hr = RegisterAPO(GainApo::s_registration);
    return hr;
}

STDAPI DllUnregisterServer() {
    HRESULT apoResult = UnregisterAPO(CLSID_AudioLoweringApo);
    wchar_t classKey[128];
    HRESULT hr = classKeyPath(L"", classKey, _countof(classKey));
    if (FAILED(hr)) return hr;
    LSTATUS status = RegDeleteTreeW(HKEY_LOCAL_MACHINE, classKey);
    if (status != ERROR_SUCCESS && status != ERROR_FILE_NOT_FOUND) return HRESULT_FROM_WIN32(static_cast<DWORD>(status));
    return apoResult;
}
