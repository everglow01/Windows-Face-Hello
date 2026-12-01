#include <new>
#include <algorithm>
#include "LocalAccount.h"
#include <shlguid.h>
#include <shlwapi.h>
#include "CFaceProvider.h"
#include <wtsapi32.h>
#include "common.h"
#include "helpers.h"

namespace
{
constexpr DWORD kAuthScopeLogon = 0x1;
constexpr DWORD kAuthScopeUnlock = 0x2;
constexpr DWORD kAuthScopeDefault = kAuthScopeLogon | kAuthScopeUnlock;

DWORD ReadAuthScope()
{
    HANDLE file = CreateFileW(
        L"C:\\ProgramData\\FaceHello\\auth_scope.txt", GENERIC_READ,
        FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE, nullptr,
        OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, nullptr);
    if (file == INVALID_HANDLE_VALUE)
    {
        return kAuthScopeDefault;
    }

    LARGE_INTEGER size = {};
    if (!GetFileSizeEx(file, &size) || size.QuadPart != 1)
    {
        CloseHandle(file);
        return kAuthScopeDefault;
    }

    char value = '\0';
    DWORD read = 0;
    const BOOL ok = ReadFile(file, &value, 1, &read, nullptr);
    CloseHandle(file);
    if (!ok || read != 1 || value < '0' || value > '3')
    {
        return kAuthScopeDefault;
    }
    return static_cast<DWORD>(value - '0');
}

enum class SessionUserState
{
    Unknown,
    Absent,
    Present,
};

SessionUserState CurrentSessionUserState()
{
    LPWSTR user = nullptr;
    DWORD bytes = 0;
    const BOOL ok = WTSQuerySessionInformationW(
        WTS_CURRENT_SERVER_HANDLE, WTS_CURRENT_SESSION,
        WTSUserName, &user, &bytes);
    if (!ok)
    {
        return SessionUserState::Unknown;
    }
    const bool hasUser = user != nullptr && bytes > sizeof(wchar_t) && user[0] != L'\0';
    if (user)
    {
        WTSFreeMemory(user);
    }
    return hasUser ? SessionUserState::Present : SessionUserState::Absent;
}

// 当前 LogonUI 是否跑在远程(RDP 等)会话里。
// 摄像头接在物理机上,拍到的是坐在机器前的人,而不是远程发起登录的人:远程会话若也出
// 刷脸磁贴,远程一方就能借本机摄像头前的人完成认证。Windows Hello 生物识别同样不在远程
// 会话里提供。协议类型:0 = 控制台,1 = 旧版 ICA,2 = RDP;再用 SM_REMOTESESSION 兜底。
bool IsRemoteSession()
{
    LPWSTR buffer = nullptr;
    DWORD bytes = 0;
    if (WTSQuerySessionInformationW(
            WTS_CURRENT_SERVER_HANDLE, WTS_CURRENT_SESSION,
            WTSClientProtocolType, &buffer, &bytes))
    {
        const bool remote = buffer != nullptr && bytes >= sizeof(USHORT)
            && *reinterpret_cast<const USHORT*>(buffer) != 0;
        if (buffer)
        {
            WTSFreeMemory(buffer);
        }
        if (remote)
        {
            return true;
        }
    }
    return GetSystemMetrics(SM_REMOTESESSION) != 0;
}

bool IsUsageScenarioEnabled(CREDENTIAL_PROVIDER_USAGE_SCENARIO cpus)
{
    const DWORD scope = ReadAuthScope();
    if (cpus == CPUS_LOGON)
    {
        // Windows 10+ 通常把登录与解锁都作为 CPUS_LOGON。已有会话用户表示
        // Win+L 恢复;没有会话用户才是开机 / 注销后的登录。
        const SessionUserState state = CurrentSessionUserState();
        if (state == SessionUserState::Unknown)
        {
            // 无法区分时只接受两个场景都启用,避免违反用户明确关闭的范围。
            return (scope & kAuthScopeDefault) == kAuthScopeDefault;
        }
        const DWORD required = state == SessionUserState::Present
            ? kAuthScopeUnlock : kAuthScopeLogon;
        return (scope & required) != 0;
    }
    if (cpus == CPUS_UNLOCK_WORKSTATION)
    {
        // 旧系统或特定组策略仍可能显式发送解锁场景。
        return (scope & kAuthScopeUnlock) != 0;
    }
    return false;
}
}

// 字段定义,Provider 与 Credential 共用(声明在 common.h)。
static wchar_t g_imageLabel[] = L"Image";
static wchar_t g_faceLabel[] = L"Face Unlock";
static wchar_t g_submitLabel[] = L"\x5237\x8138\x89e3\x9501";
static wchar_t g_statusLabel[] = L"Status";

const CREDENTIAL_PROVIDER_FIELD_DESCRIPTOR g_fieldDescriptors[FFI_NUM_FIELDS] =
{
    { FFI_TILEIMAGE, CPFT_TILE_IMAGE,    g_imageLabel, CPFG_CREDENTIAL_PROVIDER_LOGO },
    { FFI_LABEL,     CPFT_LARGE_TEXT,    g_faceLabel },
    { FFI_SUBMIT,    CPFT_SUBMIT_BUTTON, g_submitLabel },
    { FFI_STATUS,    CPFT_SMALL_TEXT,    g_statusLabel },
    { FFI_PROVIDER_LABEL, CPFT_SMALL_TEXT, g_faceLabel, CPFG_CREDENTIAL_PROVIDER_LABEL },
};

const FIELD_STATE_PAIR g_fieldStatePairs[FFI_NUM_FIELDS] =
{
    { CPFS_DISPLAY_IN_BOTH,          CPFIS_NONE }, // tile image
    { CPFS_DISPLAY_IN_BOTH,          CPFIS_NONE }, // label
    { CPFS_DISPLAY_IN_SELECTED_TILE, CPFIS_NONE }, // submit button
    { CPFS_DISPLAY_IN_SELECTED_TILE, CPFIS_NONE }, // status text
    { CPFS_HIDDEN, CPFIS_NONE }, // sign-in option name
};

AutoLogonBridge::AutoLogonBridge()
    : _cRef(1), _events(nullptr), _context(0), _active(1), _requested(0)
{
    InitializeSRWLock(&_lock);
}

AutoLogonBridge::~AutoLogonBridge()
{
    UnAdvise();
}

ULONG AutoLogonBridge::AddRef()
{
    return InterlockedIncrement(&_cRef);
}

ULONG AutoLogonBridge::Release()
{
    LONG value = InterlockedDecrement(&_cRef);
    if (value == 0)
    {
        delete this;
    }
    return value;
}

void AutoLogonBridge::Advise(ICredentialProviderEvents* events, UINT_PTR context)
{
    if (events)
    {
        events->AddRef();
    }
    AcquireSRWLockExclusive(&_lock);
    ICredentialProviderEvents* old = _events;
    _events = events;
    _context = context;
    ReleaseSRWLockExclusive(&_lock);
    if (old)
    {
        old->Release();
    }
}

void AutoLogonBridge::UnAdvise()
{
    AcquireSRWLockExclusive(&_lock);
    ICredentialProviderEvents* old = _events;
    _events = nullptr;
    _context = 0;
    ReleaseSRWLockExclusive(&_lock);
    if (old)
    {
        old->Release();
    }
}

ULONGLONG AutoLogonBridge::Select(CFaceCredential* tile, bool renew)
{
    AcquireSRWLockExclusive(&_lock);
    if (renew && _selected != tile)
    {
        ReleaseSRWLockExclusive(&_lock);
        return 0;
    }
    if (_selected != tile || renew)
    {
        _selected = tile;
        ++_epoch;
        InterlockedExchange(&_requested, 0);
    }
    const auto epoch = _epoch;
    ReleaseSRWLockExclusive(&_lock);
    return epoch;
}

void AutoLogonBridge::Deselect(CFaceCredential* tile)
{
    AcquireSRWLockExclusive(&_lock);
    if (_selected == tile)
    {
        _selected = nullptr;
        ++_epoch;
        InterlockedExchange(&_requested, 0);
    }
    ReleaseSRWLockExclusive(&_lock);
}

bool AutoLogonBridge::IsCurrent(CFaceCredential* tile, ULONGLONG epoch)
{
    AcquireSRWLockShared(&_lock);
    const bool current = _active && _selected == tile && _epoch == epoch;
    ReleaseSRWLockShared(&_lock);
    return current;
}

void AutoLogonBridge::Signal(CFaceCredential* tile, ULONGLONG epoch)
{
    ICredentialProviderEvents* events = nullptr;
    UINT_PTR context = 0;
    AcquireSRWLockExclusive(&_lock);
    if (_active && _selected == tile && _epoch == epoch)
    {
        InterlockedExchange(&_requested, 1);
        if (_events)
        {
            events = _events;
            events->AddRef();
            context = _context;
            _notifyingEpoch = epoch;
        }
    }
    ReleaseSRWLockExclusive(&_lock);
    if (events)
    {
        events->CredentialsChanged(context);
        AcquireSRWLockExclusive(&_lock);
        if (_notifyingEpoch == epoch) _notifyingEpoch = 0;
        ReleaseSRWLockExclusive(&_lock);
        events->Release();
    }
}

void AutoLogonBridge::Clear(CFaceCredential* tile, ULONGLONG epoch)
{
    AcquireSRWLockExclusive(&_lock);
    if (_selected == tile && _epoch == epoch) InterlockedExchange(&_requested, 0);
    ReleaseSRWLockExclusive(&_lock);
}

bool AutoLogonBridge::IsRequested()
{
    return InterlockedCompareExchange(&_requested, 0, 0) != 0;
}

bool AutoLogonBridge::ClaimScanStart(bool automatic)
{
    const bool first = InterlockedExchange(&_scanStarted, 1) == 0;
    return first || !automatic;
}

void AutoLogonBridge::ResetScanStart()
{
    InterlockedExchange(&_scanStarted, 0);
}

bool AutoLogonBridge::IsNotifying(CFaceCredential* tile, ULONGLONG epoch)
{
    AcquireSRWLockShared(&_lock);
    const bool notifying = _selected == tile && _epoch == epoch && _notifyingEpoch == epoch;
    ReleaseSRWLockShared(&_lock);
    return notifying;
}

void AutoLogonBridge::Deactivate()
{
    InterlockedExchange(&_active, 0);
    InterlockedExchange(&_requested, 0);
    UnAdvise();
}

CFaceProvider::CFaceProvider()
    : _cRef(1), _autoLogon(new (std::nothrow) AutoLogonBridge())
{
    DllAddRef();
}

CFaceProvider::~CFaceProvider()
{
    if (_autoLogon)
    {
        _autoLogon->Deactivate();
    }
    _ReleaseEnumeratedCredentials();
    if (_autoLogon)
    {
        _autoLogon->Release();
        _autoLogon = nullptr;
    }
    DllRelease();
}

// IUnknown
IFACEMETHODIMP_(ULONG) CFaceProvider::AddRef()
{
    return InterlockedIncrement(&_cRef);
}

IFACEMETHODIMP_(ULONG) CFaceProvider::Release()
{
    LONG cRef = InterlockedDecrement(&_cRef);
    if (cRef == 0)
    {
        delete this;
    }
    return cRef;
}

IFACEMETHODIMP CFaceProvider::QueryInterface(REFIID riid, void** ppv)
{
    static const QITAB qit[] =
    {
        QITABENT(CFaceProvider, ICredentialProvider),
        QITABENT(CFaceProvider, ICredentialProviderWithDisplayState),
        QITABENT(CFaceProvider, ICredentialProviderSetUserArray),
        { nullptr },
    };
    return QISearch(this, qit, riid, ppv);
}

// 只在登录和解锁工作站两个场景出磁贴;其余场景不接管。远程会话一律不出磁贴。
IFACEMETHODIMP CFaceProvider::SetUsageScenario(
    CREDENTIAL_PROVIDER_USAGE_SCENARIO cpus, DWORD /*dwFlags*/)
{
    if ((cpus != CPUS_LOGON && cpus != CPUS_UNLOCK_WORKSTATION) || IsRemoteSession()
        || !IsUsageScenarioEnabled(cpus))
    {
        _cpus = CPUS_INVALID;
        _ReleaseEnumeratedCredentials();
        return E_NOTIMPL;
    }
    if (_cpus != cpus) _ReleaseEnumeratedCredentials();
    _cpus = cpus;
    return S_OK;
}

// 本 Provider 只枚举自己的磁贴,不处理外部反序列化。
IFACEMETHODIMP CFaceProvider::SetSerialization(
    const CREDENTIAL_PROVIDER_CREDENTIAL_SERIALIZATION* /*pcpcs*/)
{
    return E_NOTIMPL;
}

IFACEMETHODIMP CFaceProvider::Advise(ICredentialProviderEvents* pcpe, UINT_PTR upAdviseContext)
{
    if (_autoLogon)
    {
        _autoLogon->Advise(pcpe, upAdviseContext);
    }
    return S_OK;
}

IFACEMETHODIMP CFaceProvider::UnAdvise()
{
    if (_autoLogon)
    {
        _autoLogon->UnAdvise();
    }
    return S_OK;
}

IFACEMETHODIMP CFaceProvider::GetFieldDescriptorCount(DWORD* pdwCount)
{
    *pdwCount = FFI_NUM_FIELDS;
    return S_OK;
}

IFACEMETHODIMP CFaceProvider::GetFieldDescriptorAt(
    DWORD dwIndex, CREDENTIAL_PROVIDER_FIELD_DESCRIPTOR** ppcpfd)
{
    if (dwIndex < FFI_NUM_FIELDS && ppcpfd)
    {
        return FieldDescriptorCoAllocCopy(g_fieldDescriptors[dwIndex], ppcpfd);
    }
    return E_INVALIDARG;
}

IFACEMETHODIMP CFaceProvider::GetCredentialCount(
    DWORD* pdwCount, DWORD* pdwDefault, BOOL* pbAutoLogonWithDefault)
{
    if (!pdwCount || !pdwDefault || !pbAutoLogonWithDefault) return E_POINTER;
    *pdwCount = 0;
    *pdwDefault = CREDENTIAL_PROVIDER_NO_DEFAULT;
    *pbAutoLogonWithDefault = FALSE;
    if (_cpus == CPUS_INVALID || !_autoLogon) return S_OK;
    if (_credentials.empty())
    {
        try
        {
            _credentials.reserve(_sids.size());
            for (const auto& sid : _sids)
            {
                auto* tile = new (std::nothrow) CFaceCredential();
                if (!tile) { _ReleaseEnumeratedCredentials(); return E_OUTOFMEMORY; }
                _credentials.push_back(tile);
                HRESULT hr = tile->Initialize(_cpus, _autoLogon, sid);
                if (FAILED(hr)) { _ReleaseEnumeratedCredentials(); return hr; }
                tile->SetSignInState(_signInVisible, false);
            }
        }
        catch (const std::bad_alloc&) { _ReleaseEnumeratedCredentials(); return E_OUTOFMEMORY; }
    }
    *pdwCount = static_cast<DWORD>(_credentials.size());
    if (*pdwCount == 1) *pdwDefault = 0;
    if (_autoLogon->IsRequested())
    {
        for (DWORD i = 0; i < *pdwCount; ++i)
        {
            if (_credentials[i]->OfferDefault())
            {
                *pdwDefault = i;
                *pbAutoLogonWithDefault = TRUE;
                break;
            }
        }
    }
    return S_OK;
}

IFACEMETHODIMP CFaceProvider::GetCredentialAt(DWORD index, ICredentialProviderCredential** result)
{
    if (!result) return E_POINTER;
    *result = nullptr;
    return index < _credentials.size() ? _credentials[index]->QueryInterface(IID_PPV_ARGS(result)) : E_INVALIDARG;
}

IFACEMETHODIMP CFaceProvider::SetUserArray(ICredentialProviderUserArray* users)
{
    std::vector<std::wstring> sids;
    DWORD count = 0;
    HRESULT hr = users ? users->GetCount(&count) : S_OK;
    try
    {
        for (DWORD i = 0; SUCCEEDED(hr) && i < count; ++i)
        {
            ICredentialProviderUser* user = nullptr;
            hr = users->GetAt(i, &user);
            if (FAILED(hr) || !user) { hr = E_UNEXPECTED; break; }
            PWSTR sid = nullptr;
            HRESULT sidHr = user->GetSid(&sid);
            user->Release();
            std::wstring id;
            if (SUCCEEDED(sidHr) && sid) id.assign(sid);
            CoTaskMemFree(sid);
            std::wstring name, domain;
            if (LocalAccountForSid(id, name, domain)
                && std::find(sids.begin(), sids.end(), id) == sids.end())
                sids.push_back(std::move(id));
        }
    }
    catch (const std::bad_alloc&) { hr = E_OUTOFMEMORY; }
    if (FAILED(hr)) sids.clear();
    if (!std::is_permutation(sids.begin(), sids.end(), _sids.begin(), _sids.end()))
    {
        _ReleaseEnumeratedCredentials();
        _sids.swap(sids);
    }
    return hr;
}

IFACEMETHODIMP CFaceProvider::SetDisplayState(DWORD flags)
{
    constexpr DWORD awake = 0x01;
    constexpr DWORD curtain = 0x04;
    constexpr DWORD curtainMoving = 0x08;
    constexpr DWORD providerVisible = 0x80;
    constexpr DWORD shuttingDown = 0x1000;
    // 只在见过锁屏封面后接受可见的登录页状态。仅点亮屏幕或预选磁贴都不会开摄像头。
    _sawLockCover = _sawLockCover || (flags & curtain) != 0;
    _signInVisible = _sawLockCover && (flags & (awake | providerVisible)) == (awake | providerVisible)
        && !(flags & (curtain | curtainMoving | shuttingDown));
    const bool ended = (flags & (curtain | shuttingDown)) != 0;
    for (auto* tile : _credentials)
        tile->SetSignInState(_signInVisible, ended);
    if (ended && _autoLogon) _autoLogon->ResetScanStart();
    return S_OK;
}

void CFaceProvider::_ReleaseEnumeratedCredentials()
{
    for (auto* tile : _credentials)
    {
        tile->Retire();
        tile->Release();
    }
    _credentials.clear();
}

HRESULT CFaceProvider_CreateInstance(REFIID riid, void** ppv)
{
    HRESULT hr;
    CFaceProvider* pProvider = new (std::nothrow) CFaceProvider();
    if (pProvider)
    {
        hr = pProvider->QueryInterface(riid, ppv);
        pProvider->Release();
    }
    else
    {
        hr = E_OUTOFMEMORY;
    }
    return hr;
}
