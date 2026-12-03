#include <new>
#include <thread>
#include <mutex>
#include <algorithm>
#include <chrono>
#include <roapi.h>
#include "LocalAccount.h"
#include <string>
#include <string_view>
#include <shlwapi.h>
#include <ntsecapi.h>
#include <wincodec.h>
#include <strsafe.h>
#include "CFaceCredential.h"
#include "CFaceProvider.h"
#include "common.h"
#include "PipeClient.h"
#include "CredVault.h"
#include "KerbHelpers.h"
#include "guid.h"

// Windows 可能在自动提交后要求确认。短时保留已验证的结果，等待同一磁贴提交。
constexpr ULONGLONG kAutomaticResultMs = 10000;
constexpr DWORD kScanTimeoutMs = 120000;

extern "C" IMAGE_DOS_HEADER __ImageBase;

// Reuse the console icon for the sign-in option when no custom image is set.
static HBITMAP _DefaultTileBitmap(int w, int h)
{
    BITMAPINFO bmi = {};
    bmi.bmiHeader.biSize = sizeof(BITMAPINFOHEADER);
    bmi.bmiHeader.biWidth = w;
    bmi.bmiHeader.biHeight = -h; // 负高 = 自上而下
    bmi.bmiHeader.biPlanes = 1;
    bmi.bmiHeader.biBitCount = 32;
    bmi.bmiHeader.biCompression = BI_RGB;

    void* pBits = nullptr;
    HBITMAP hbmp = CreateDIBSection(nullptr, &bmi, DIB_RGB_COLORS, &pBits, nullptr, 0);
    if (hbmp && pBits)
    {
        DWORD* px = static_cast<DWORD*>(pBits);
        for (int i = 0; i < w * h; ++i)
        {
            px[i] = 0xFF253245;
        }
        HICON icon = static_cast<HICON>(LoadImageW(reinterpret_cast<HINSTANCE>(&__ImageBase),
            MAKEINTRESOURCEW(101), IMAGE_ICON, w, h, LR_SHARED));
        HDC dc = CreateCompatibleDC(nullptr);
        if (dc)
        {
            HGDIOBJ old = SelectObject(dc, hbmp);
            if (icon) DrawIconEx(dc, 0, 0, icon, w, h, 0, nullptr, DI_NORMAL);
            SelectObject(dc, old);
            DeleteDC(dc);
        }
    }
    return hbmp;
}

// 用 WIC 解码 png/jpg/bmp,按短边居中裁成正方形(不拉伸变形)再缩放到 w×h,
// 转成 top-down 32bpp 后返回 HBITMAP。
// 任一步失败返回 nullptr,交由调用方回退纯色占位图。
static HBITMAP _LoadBitmapFromFileWIC(PCWSTR path, int w, int h)
{
    // CP 跑在 LogonUI 进程,COM 一般已初始化;RPC_E_CHANGED_MODE 视为已初始化、不反初始化。
    HRESULT hrInit = CoInitializeEx(nullptr, COINIT_APARTMENTTHREADED);
    bool needUninit = SUCCEEDED(hrInit);

    HBITMAP hbmp = nullptr;
    IWICImagingFactory* pFactory = nullptr;
    IWICBitmapDecoder* pDecoder = nullptr;
    IWICBitmapFrameDecode* pFrame = nullptr;
    IWICBitmapClipper* pClipper = nullptr;
    IWICBitmapScaler* pScaler = nullptr;
    IWICFormatConverter* pConverter = nullptr;

    HRESULT hr = CoCreateInstance(CLSID_WICImagingFactory, nullptr, CLSCTX_INPROC_SERVER,
                                  IID_PPV_ARGS(&pFactory));
    if (SUCCEEDED(hr))
        hr = pFactory->CreateDecoderFromFilename(path, nullptr, GENERIC_READ,
                                                 WICDecodeMetadataCacheOnDemand, &pDecoder);
    if (SUCCEEDED(hr))
        hr = pDecoder->GetFrame(0, &pFrame);
    // 按短边取中间正方形:避免非正方形图被直接缩放拉伸变形
    UINT uiW = 0, uiH = 0;
    if (SUCCEEDED(hr))
        hr = pFrame->GetSize(&uiW, &uiH);
    if (SUCCEEDED(hr))
        hr = pFactory->CreateBitmapClipper(&pClipper);
    if (SUCCEEDED(hr))
    {
        const UINT side = (uiW < uiH) ? uiW : uiH;
        WICRect rc = { static_cast<INT>((uiW - side) / 2),
                       static_cast<INT>((uiH - side) / 2),
                       static_cast<INT>(side), static_cast<INT>(side) };
        hr = pClipper->Initialize(pFrame, &rc);
    }
    if (SUCCEEDED(hr))
        hr = pFactory->CreateBitmapScaler(&pScaler);
    if (SUCCEEDED(hr))
        hr = pScaler->Initialize(pClipper, w, h, WICBitmapInterpolationModeFant);
    if (SUCCEEDED(hr))
        hr = pFactory->CreateFormatConverter(&pConverter);
    if (SUCCEEDED(hr))
        hr = pConverter->Initialize(pScaler, GUID_WICPixelFormat32bppPBGRA,
                                    WICBitmapDitherTypeNone, nullptr, 0.0,
                                    WICBitmapPaletteTypeCustom);
    if (SUCCEEDED(hr))
    {
        BITMAPINFO bmi = {};
        bmi.bmiHeader.biSize = sizeof(BITMAPINFOHEADER);
        bmi.bmiHeader.biWidth = w;
        bmi.bmiHeader.biHeight = -h; // 负高 = 自上而下,与 _CreateSolidBitmap 一致
        bmi.bmiHeader.biPlanes = 1;
        bmi.bmiHeader.biBitCount = 32;
        bmi.bmiHeader.biCompression = BI_RGB;

        void* pBits = nullptr;
        HBITMAP hTmp = CreateDIBSection(nullptr, &bmi, DIB_RGB_COLORS, &pBits, nullptr, 0);
        if (hTmp && pBits)
        {
            const UINT stride = static_cast<UINT>(w) * 4;
            const UINT cbBuffer = stride * static_cast<UINT>(h);
            hr = pConverter->CopyPixels(nullptr, stride, cbBuffer,
                                        static_cast<BYTE*>(pBits));
            if (SUCCEEDED(hr))
                hbmp = hTmp;
            else
                DeleteObject(hTmp);
        }
    }

    if (pConverter) pConverter->Release();
    if (pScaler)    pScaler->Release();
    if (pClipper)   pClipper->Release();
    if (pFrame)     pFrame->Release();
    if (pDecoder)   pDecoder->Release();
    if (pFactory)   pFactory->Release();
    if (needUninit) CoUninitialize();
    return hbmp;
}

// 在 dir 里找第一张 png/jpg/jpeg/bmp,把全路径写进 outPath。找到返回 true。
static bool _FindFirstImageInFolder(PCWSTR dir, PWSTR outPath, size_t cch)
{
    wchar_t pattern[MAX_PATH];
    if (FAILED(StringCchCopyW(pattern, ARRAYSIZE(pattern), dir)) ||
        FAILED(StringCchCatW(pattern, ARRAYSIZE(pattern), L"*")))
        return false;

    WIN32_FIND_DATAW fd = {};
    HANDLE hFind = FindFirstFileW(pattern, &fd);
    if (hFind == INVALID_HANDLE_VALUE)
        return false;

    bool found = false;
    do
    {
        if (fd.dwFileAttributes & FILE_ATTRIBUTE_DIRECTORY)
            continue;
        PCWSTR ext = PathFindExtensionW(fd.cFileName);
        if (_wcsicmp(ext, L".png") == 0 || _wcsicmp(ext, L".jpg") == 0 ||
            _wcsicmp(ext, L".jpeg") == 0 || _wcsicmp(ext, L".bmp") == 0)
        {
            if (SUCCEEDED(StringCchCopyW(outPath, cch, dir)) &&
                SUCCEEDED(StringCchCatW(outPath, cch, fd.cFileName)))
                found = true;
            break;
        }
    } while (FindNextFileW(hFind, &fd));

    FindClose(hFind);
    return found;
}

// 读 C:\ProgramData\FaceHello\lang.txt(控制台 / 服务写的语言镜像)。内容以 "en" 开头
// 返回 true(英文),否则一律按中文(默认)。CP 在锁屏是 SYSTEM,可读该 ASCII 路径;
// 控制台读不了 DPAPI 人脸库,故语言以此明文文件跨进程传递。
static bool _IsEnglishUI()
{
    HANDLE h = CreateFileW(L"C:\\ProgramData\\FaceHello\\lang.txt", GENERIC_READ,
                           FILE_SHARE_READ, nullptr, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, nullptr);
    if (h == INVALID_HANDLE_VALUE)
        return false;
    char buf[8] = {};
    DWORD read = 0;
    bool en = ReadFile(h, buf, sizeof(buf) - 1, &read, nullptr) && read >= 2 &&
              buf[0] == 'e' && buf[1] == 'n';
    CloseHandle(h);
    return en;
}

static int _ReadHotkeyVk()
{
    HANDLE h = CreateFileW(L"C:\\ProgramData\\FaceHello\\hotkey.txt", GENERIC_READ,
                           FILE_SHARE_READ, nullptr, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, nullptr);
    if (h == INVALID_HANDLE_VALUE)
        return 0;
    char buf[32] = {};
    DWORD read = 0;
    ReadFile(h, buf, sizeof(buf) - 1, &read, nullptr);
    CloseHandle(h);
    std::string s(buf);
    while (!s.empty() && (s.back() == '\r' || s.back() == '\n' || s.back() == ' '))
        s.pop_back();
    for (char& c : s)
    {
        if (c >= 'a' && c <= 'z')
            c = static_cast<char>(c - 'a' + 'A');
    }
    if (s == "SPACE")
        return VK_SPACE;
    if (s == "ENTER")
        return VK_RETURN;
    if (s.size() == 1 && ((s[0] >= 'A' && s[0] <= 'Z') || (s[0] >= '0' && s[0] <= '9')))
        return static_cast<unsigned char>(s[0]);
    return 0;
}

CFaceCredential::StartMode CFaceCredential::_ReadStartMode()
{
    HANDLE file = CreateFileW(L"C:\\ProgramData\\FaceHello\\unlock_start_mode.txt", GENERIC_READ,
                              FILE_SHARE_READ, nullptr, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, nullptr);
    if (file == INVALID_HANDLE_VALUE)
    {
        const DWORD error = GetLastError();
        return error == ERROR_FILE_NOT_FOUND || error == ERROR_PATH_NOT_FOUND
            ? StartMode::SignIn : StartMode::Manual;
    }
    char buffer[16];
    DWORD bytes = 0;
    const BOOL ok = ReadFile(file, buffer, sizeof(buffer), &bytes, nullptr);
    CloseHandle(file);
    if (ok)
    {
        const std::string_view mode(buffer, bytes);
        if (mode == "signin")
            return StartMode::SignIn;
    }
    return StartMode::Manual;
}

CFaceCredential::CFaceCredential()
    : _cRef(1), _en(false), _cpus(CPUS_INVALID), _autoLogon(nullptr),
      _pCredProvCredentialEvents(nullptr), _authState(AuthState::Idle),
      _failCount(0), _hotkeyVk(0)
{
    ZeroMemory(_rgFieldStrings, sizeof(_rgFieldStrings));
    InitializeCriticalSection(&_cs);
    DllAddRef();
}

CFaceCredential::~CFaceCredential()
{
    if (_uiContext) _uiContext->Release();
    DeleteCriticalSection(&_cs);
    for (PWSTR& s : _rgFieldStrings)
    {
        CoTaskMemFree(s);
        s = nullptr;
    }
    if (_pCredProvCredentialEvents)
    {
        _pCredProvCredentialEvents->Release();
        _pCredProvCredentialEvents = nullptr;
    }
    if (_autoLogon)
    {
        _autoLogon->Release();
        _autoLogon = nullptr;
    }
    DllRelease();
}

HRESULT CFaceCredential::Initialize(CREDENTIAL_PROVIDER_USAGE_SCENARIO cpus, AutoLogonBridge* autoLogon,
                                    const std::wstring& sid)
{
    _sid = sid;
    HRESULT contextHr = CoGetObjectContext(IID_PPV_ARGS(&_uiContext));
    if (FAILED(contextHr)) return contextHr;
    _cpus = cpus;
    _autoLogon = autoLogon;
    if (_autoLogon)
    {
        _autoLogon->AddRef();
    }
    _en = _IsEnglishUI();  // 读一次语言镜像,贯穿本磁贴所有文案
    _hotkeyVk = _ReadHotkeyVk();
    _startMode = _ReadStartMode();
    HRESULT hr = SHStrDupW(_L(L"面部解锁", L"Face Unlock"), &_rgFieldStrings[FFI_LABEL]);
    if (SUCCEEDED(hr))
    {
        hr = SHStrDupW(L"", &_rgFieldStrings[FFI_STATUS]);
    }
    return hr;
}

// IUnknown
IFACEMETHODIMP_(ULONG) CFaceCredential::AddRef()
{
    return InterlockedIncrement(&_cRef);
}

IFACEMETHODIMP_(ULONG) CFaceCredential::Release()
{
    LONG cRef = InterlockedDecrement(&_cRef);
    if (cRef == 0)
    {
        delete this;
    }
    return cRef;
}

IFACEMETHODIMP CFaceCredential::QueryInterface(REFIID riid, void** ppv)
{
    static const QITAB qit[] =
    {
        QITABENT(CFaceCredential, ICredentialProviderCredential),
        QITABENT(CFaceCredential, ICredentialProviderCredential2),
        { nullptr },
    };
    return QISearch(this, qit, riid, ppv);
}

IFACEMETHODIMP CFaceCredential::GetUserSid(PWSTR* sid)
{
    if (!sid) return E_POINTER;
    return SHStrDupW(_sid.c_str(), sid);
}

IFACEMETHODIMP CFaceCredential::Advise(ICredentialProviderCredentialEvents* pcpce)
{
    if (pcpce)
    {
        pcpce->AddRef();
    }
    EnterCriticalSection(&_cs);
    ICredentialProviderCredentialEvents* old = _pCredProvCredentialEvents;
    _pCredProvCredentialEvents = pcpce;
    LeaveCriticalSection(&_cs);
    if (old)
    {
        old->Release();
    }
    return S_OK;
}

IFACEMETHODIMP CFaceCredential::UnAdvise()
{
    EnterCriticalSection(&_cs);
    // The event sink belongs to the view. Selection belongs to Set(De)Selected.
    ICredentialProviderCredentialEvents* old = _pCredProvCredentialEvents;
    _pCredProvCredentialEvents = nullptr;
    LeaveCriticalSection(&_cs);
    if (old)
    {
        old->Release();
    }
    return S_OK;
}

IFACEMETHODIMP CFaceCredential::SetSelected(BOOL* pbAutoLogon)
{
    if (!pbAutoLogon) return E_POINTER;
    *pbAutoLogon = FALSE;
    EnterCriticalSection(&_cs);
    if (_retired) { LeaveCriticalSection(&_cs); return S_FALSE; }
    if (!_selected && _authState == AuthState::Success && !_autoLogon->IsNotifying(this, _epoch))
        _autoLogon->Deselect(this);
    const auto epoch = _autoLogon->Select(this);
    if (_epoch != epoch)
        _ClearResultLocked();
    _epoch = epoch;
    _selected = true;
    const bool firstReady = _authState == AuthState::Idle && _failCount == 0;
    *pbAutoLogon = _CanUseResultLocked() && _autoLogon->IsRequested();
    LeaveCriticalSection(&_cs);
    if (firstReady) _SetStatus(_L(L"按 → 开始刷脸", L"Press → to start face unlock"), epoch);
    _StartHotkeyThread();
    if (_startMode == StartMode::SignIn) _StartAuthThread(true);
    return S_OK;
}

void CFaceCredential::_ClearResultLocked()
{
    _authState = AuthState::Idle;
    _authUser.clear();
    _secretId.clear();
    _automaticResultUntil = 0;
    _defaultOffered = false;
}

IFACEMETHODIMP CFaceCredential::SetDeselected()
{
    EnterCriticalSection(&_cs);
    // An already enumerated default can be serialized after this view detaches.
    // A new selection, lock cover or account-list change invalidates its epoch.
    const bool refresh = _CanUseResultLocked() && (_autoLogon->IsNotifying(this, _epoch)
        || (_defaultOffered && _autoLogon->IsRequested()));
    _selected = false;
    if (!refresh)
    {
        if (_autoLogon) _autoLogon->Deselect(this);
        _ClearResultLocked();
    }
    LeaveCriticalSection(&_cs);
    return S_OK;
}

void CFaceCredential::Retire()
{
    EnterCriticalSection(&_cs);
    _retired = true;
    _selected = false;
    if (_autoLogon) _autoLogon->Deselect(this);
    _ClearResultLocked();
    LeaveCriticalSection(&_cs);
    UnAdvise();
}

void CFaceCredential::SetSignInState(bool visible, bool ended)
{
    EnterCriticalSection(&_cs);
    _signInVisible = visible;
    if (ended)
    {
        if (_selected) _epoch = _autoLogon->Select(this, true);
        else _autoLogon->Deselect(this);
        _ClearResultLocked();
    }
    LeaveCriticalSection(&_cs);
    if (visible)
    {
        _StartHotkeyThread();
        if (_startMode == StartMode::SignIn) _StartAuthThread(true);
    }
}

bool CFaceCredential::_CurrentLocked(ULONGLONG epoch)
{
    return !_retired && epoch && epoch == _epoch && _autoLogon->IsCurrent(this, epoch);
}

bool CFaceCredential::_CanUseResultLocked()
{
    return _authState == AuthState::Success && _CurrentLocked(_epoch)
        && GetTickCount64() < _automaticResultUntil && (_selected || _autoLogon->IsNotifying(this, _epoch)
            || (_defaultOffered && _autoLogon->IsRequested()));
}

bool CFaceCredential::HasReadyResult()
{
    EnterCriticalSection(&_cs);
    const bool ready = _CanUseResultLocked();
    LeaveCriticalSection(&_cs);
    return ready;
}

bool CFaceCredential::OfferDefault()
{
    EnterCriticalSection(&_cs);
    // A detached tile may finish a submission already offered to Windows, but
    // cannot become the default of a later enumeration on another sign-in option.
    const bool ready = (_selected || _autoLogon->IsNotifying(this, _epoch))
        && _CanUseResultLocked() && _autoLogon->IsRequested();
    _defaultOffered = ready;
    LeaveCriticalSection(&_cs);
    return ready;
}

bool CFaceCredential::_Running(ULONGLONG epoch)
{
    EnterCriticalSection(&_cs);
    const bool running = _selected && _CurrentLocked(epoch) && _authState == AuthState::Running;
    LeaveCriticalSection(&_cs);
    return running;
}

void CFaceCredential::_StartAuthThread(bool automatic, ULONGLONG expectedEpoch)
{
    if (automatic)
    {
        DWORD session = 0;
        const DWORD console = WTSGetActiveConsoleSessionId();
        if (console == 0xFFFFFFFF || !ProcessIdToSessionId(GetCurrentProcessId(), &session)
            || session != console || GetSystemMetrics(SM_REMOTESESSION)) return;
    }
    EnterCriticalSection(&_cs);
    const auto epoch = _epoch;
    const bool canStart = _selected && _CurrentLocked(epoch) && (!expectedEpoch || epoch == expectedEpoch)
        && (_authState == AuthState::Idle || _authState == AuthState::Failed)
        && _failCount < kMaxFaceAttempts && (!automatic || (_startMode == StartMode::SignIn
            && _signInVisible && !_failCount)) && _autoLogon->ClaimScanStart(automatic);
    if (canStart)
    {
        _authState = AuthState::Running;
        _automaticRun = automatic;
    }
    LeaveCriticalSection(&_cs);
    if (canStart) _LaunchThread(false, epoch);
}

void CFaceCredential::_StartHotkeyThread()
{
    if (_hotkeyVk == 0 || _startMode != StartMode::Manual) return;
    EnterCriticalSection(&_cs);
    const auto epoch = _epoch;
    const bool start = _selected && _CurrentLocked(epoch) && _hotkeyEpoch != epoch;
    if (start) _hotkeyEpoch = epoch;
    LeaveCriticalSection(&_cs);
    if (start) _LaunchThread(true, epoch);
}

void CFaceCredential::_LaunchThread(bool hotkey, ULONGLONG epoch)
{
    AddRef();
    try
    {
        std::thread([this, hotkey, epoch] {
            HRESULT hr = RoInitialize(RO_INIT_MULTITHREADED);
            if (SUCCEEDED(hr))
            {
                if (hotkey) _HotkeyLoop(epoch);
                else _AuthLoop(epoch);
                RoUninitialize();
            }
            else if (!hotkey) _OnScanFailed(L"Could not initialize the scan worker", epoch);
            Release();
        }).detach();
    }
    catch (const std::exception&)
    {
        if (!hotkey) _OnScanFailed(L"Could not start the scan worker", epoch);
        Release();
    }
}

void CFaceCredential::_HotkeyLoop(ULONGLONG epoch)
{
    bool wasDown = (GetAsyncKeyState(_hotkeyVk) & 0x8000) != 0;
    for (;;)
    {
        EnterCriticalSection(&_cs);
        const bool current = _CurrentLocked(epoch);
        LeaveCriticalSection(&_cs);
        if (!current) return;
        SHORT state = GetAsyncKeyState(_hotkeyVk);
        bool down = (state & 0x8000) != 0;
        if ((state & 1) || (down && !wasDown)) _StartAuthThread(false, epoch);
        wasDown = down;
        Sleep(30);
    }
}

void CFaceCredential::_AuthLoop(ULONGLONG epoch)
{
    // A delayed start from a deselected tile must not replace the newer scan.
    static std::timed_mutex starts;
    const auto scanDeadline = GetTickCount64() + kScanTimeoutMs;
    const auto startDeadline = GetTickCount64() + PipeClient::kRequestTimeoutMs;
    std::wstring id, reason;
    {
        std::unique_lock<std::timed_mutex> guard(starts, std::defer_lock);
        const bool acquired = guard.try_lock_for(std::chrono::milliseconds(PipeClient::RemainingMs(startDeadline)));
        if (!_Running(epoch)) return;
        if (acquired) PipeClient::AuthStart(_sid, id, reason, startDeadline);
        else reason = _L(L"等待认证服务超时", L"Timed out waiting for the service");
    }
    if (id.empty()) { _OnScanFailed(reason, epoch); return; }
    reason = _L(L"扫描超时，请重试", L"Scan timed out. Try again.");
    while (_Running(epoch) && PipeClient::RemainingMs(scanDeadline))
    {
        PipeClient::ScanResult result;
        const auto pollDeadline = (std::min)(scanDeadline, GetTickCount64() + PipeClient::kRequestTimeoutMs);
        if (!PipeClient::AuthPoll(_sid, id, result, pollDeadline))
        {
            if (PipeClient::RemainingMs(scanDeadline))
                reason = _L(L"认证服务未确认本次扫描", L"Service did not confirm this scan");
            break;
        }
        if (!PipeClient::RemainingMs(scanDeadline)) break;
        if (!result.done)
        {
            if (!result.instruction.empty()) _SetStatus(result.instruction.c_str(), epoch);
            Sleep((std::min)(400UL, PipeClient::RemainingMs(scanDeadline)));
            continue;
        }
        if (!result.success) { _OnScanFailed(result.reason, epoch); return; }
        std::wstring account, domain;
        if (!LocalAccountForSid(_sid, account, domain)
            || CompareStringOrdinal(result.user.c_str(), -1, account.c_str(), -1, TRUE) != CSTR_EQUAL)
        {
            _OnScanFailed(_L(L"账户不匹配，请重新选择账户", L"Account mismatch. Select the account again."), epoch);
            return;
        }
        EnterCriticalSection(&_cs);
        const bool current = _selected && _CurrentLocked(epoch) && _authState == AuthState::Running;
        if (current && !PipeClient::RemainingMs(scanDeadline))
        {
            LeaveCriticalSection(&_cs);
            break;
        }
        if (current)
        {
            _authUser = std::move(result.user);
            _secretId = std::move(result.secretId);
            _authState = AuthState::Success;
            _automaticResultUntil = GetTickCount64() + kAutomaticResultMs;
        }
        LeaveCriticalSection(&_cs);
        if (current) _SetStatus(_L(L"识别通过，正在登录…", L"Recognized, signing in…"), epoch, true);
        return;
    }
    _OnScanFailed(reason, epoch);  // A deselected/retired attempt is ignored.
    PipeClient::AuthCancel(_sid, id);
}

void CFaceCredential::_SetStatus(PCWSTR text, ULONGLONG epoch, bool notify)
{
    // LogonUI owns these COM interfaces in its apartment. Do not call them
    // from the camera polling thread or wait for that thread on deselection.
    struct Update { CFaceCredential* tile; PCWSTR text; ULONGLONG epoch; bool notify; };
    Update update{this, text, epoch, notify};
    ComCallData call{};
    call.pUserDefined = &update;
    _uiContext->ContextCallback([](ComCallData* data) -> HRESULT {
        auto& u = *static_cast<Update*>(data->pUserDefined);
        auto* self = u.tile;
        EnterCriticalSection(&self->_cs);
        if (!self->_CurrentLocked(u.epoch) || !self->_selected)
        {
            LeaveCriticalSection(&self->_cs);
            return S_FALSE;
        }
        PWSTR& status = self->_rgFieldStrings[FFI_STATUS];
        CoTaskMemFree(status);
        status = nullptr;
        SHStrDupW(u.text, &status);
        auto* events = self->_pCredProvCredentialEvents;
        if (events) events->AddRef();
        LeaveCriticalSection(&self->_cs);
        if (events)
        {
            events->SetFieldString(self, FFI_STATUS, u.text);
            events->Release();
        }
        if (u.notify && self->HasReadyResult()) self->_autoLogon->Signal(self, u.epoch);
        return S_OK;
    }, &call, IID_ICallbackWithNoReentrancyToApplicationSTA, 5, nullptr);
}

void CFaceCredential::_OnScanFailed(const std::wstring& reason, ULONGLONG epoch)
{
    EnterCriticalSection(&_cs);
    if (!_selected || !_CurrentLocked(epoch) || _authState != AuthState::Running)
    {
        LeaveCriticalSection(&_cs);
        return;
    }
    ++_failCount;
    _authState = AuthState::Failed;
    const int remaining = kMaxFaceAttempts - _failCount;
    LeaveCriticalSection(&_cs);
    std::wstring msg = reason;
    if (remaining > 0)
        msg += _L(L"（按 → 重试，剩 ", L" (press → to retry, ") + std::to_wstring(remaining) + _L(L" 次）", L" left)");
    else msg += _L(L"（请使用密码或 PIN）", L" (use your password or PIN)");
    _SetStatus(msg.c_str(), epoch);
}

IFACEMETHODIMP CFaceCredential::GetFieldState(
    DWORD dwFieldID,
    CREDENTIAL_PROVIDER_FIELD_STATE* pcpfs,
    CREDENTIAL_PROVIDER_FIELD_INTERACTIVE_STATE* pcpfis)
{
    if (dwFieldID < FFI_NUM_FIELDS && pcpfs && pcpfis)
    {
        *pcpfs = g_fieldStatePairs[dwFieldID].cpfs;
        *pcpfis = g_fieldStatePairs[dwFieldID].cpfis;
        return S_OK;
    }
    return E_INVALIDARG;
}

IFACEMETHODIMP CFaceCredential::GetStringValue(DWORD dwFieldID, PWSTR* ppwsz)
{
    if (dwFieldID < FFI_NUM_FIELDS && ppwsz)
    {
        if (dwFieldID == FFI_PROVIDER_LABEL)
            return SHStrDupW(L"FaceHello", ppwsz);
        PCWSTR src = _rgFieldStrings[dwFieldID] ? _rgFieldStrings[dwFieldID] : L"";
        return SHStrDupW(src, ppwsz);
    }
    return E_INVALIDARG;
}

IFACEMETHODIMP CFaceCredential::GetBitmapValue(DWORD dwFieldID, HBITMAP* phbmp)
{
    if (dwFieldID == FFI_TILEIMAGE && phbmp)
    {
        // 优先用 C:\ProgramData\FaceHello\ 里的自定义头像;读不到/解码失败回退纯蓝占位。
        HBITMAP hbmp = nullptr;
        wchar_t imgPath[MAX_PATH];
        if (_FindFirstImageInFolder(L"C:\\ProgramData\\FaceHello\\", imgPath, ARRAYSIZE(imgPath)))
            hbmp = _LoadBitmapFromFileWIC(imgPath, 128, 128);
        if (!hbmp)
            hbmp = _DefaultTileBitmap(128, 128);
        if (hbmp)
        {
            *phbmp = hbmp;
            return S_OK;
        }
        return HRESULT_FROM_WIN32(GetLastError());
    }
    return E_INVALIDARG;
}

IFACEMETHODIMP CFaceCredential::GetSubmitButtonValue(DWORD dwFieldID, DWORD* pdwAdjacentTo)
{
    if (dwFieldID == FFI_SUBMIT && pdwAdjacentTo)
    {
        *pdwAdjacentTo = FFI_LABEL; // 提交按钮挂在标题旁
        return S_OK;
    }
    return E_INVALIDARG;
}

static void _ReportFail(PCWSTR msg, PWSTR* ppwszStatus, CREDENTIAL_PROVIDER_STATUS_ICON* pIcon)
{
    SHStrDupW(msg, ppwszStatus);
    *pIcon = CPSI_ERROR;
}

IFACEMETHODIMP CFaceCredential::GetSerialization(
    CREDENTIAL_PROVIDER_GET_SERIALIZATION_RESPONSE* pcpgsr,
    CREDENTIAL_PROVIDER_CREDENTIAL_SERIALIZATION* pcpcs,
    PWSTR* ppwszOptionalStatusText,
    CREDENTIAL_PROVIDER_STATUS_ICON* pcpsiOptionalStatusIcon)
{
    ZeroMemory(pcpcs, sizeof(*pcpcs));
    *pcpgsr = CPGSR_NO_CREDENTIAL_NOT_FINISHED;
    *ppwszOptionalStatusText = nullptr;
    *pcpsiOptionalStatusIcon = CPSI_NONE;

    std::wstring user, secretId;
    EnterCriticalSection(&_cs);
    const auto epoch = _epoch;
    const bool hadResult = _authState == AuthState::Success;
    const bool ready = (_selected || _defaultOffered) && _CanUseResultLocked();
    if (ready)
    {
        user = _authUser;
        secretId = _secretId;
    }
    else if (hadResult) _ClearResultLocked();
    LeaveCriticalSection(&_cs);
    if (!ready)
    {
        if (hadResult)
        {
            _autoLogon->Clear(this, epoch);
            _SetStatus(_L(L"刷脸结果已失效，按 → 重试", L"Scan expired. Press → to retry"), epoch);
        }
        else _StartAuthThread(false, epoch);
        return S_OK;
    }

    // The Windows tile determines the KERB identity. The service must confirm it.
    std::wstring domain, account, password;
    if (!LocalAccountForSid(_sid, account, domain)
        || CompareStringOrdinal(user.c_str(), -1, account.c_str(), -1, TRUE) != CSTR_EQUAL
        || !CredVault::RetrievePassword(account, secretId, password))
    {
        EnterCriticalSection(&_cs);
        if (_epoch == epoch) _ClearResultLocked();
        LeaveCriticalSection(&_cs);
        _autoLogon->Clear(this, epoch);
        _ReportFail(_L(L"无法确认此账户的登录凭据，请使用密码或 PIN",
                       L"Could not verify this account's credential. Use your password or PIN."),
                    ppwszOptionalStatusText, pcpsiOptionalStatusIcon);
        return S_OK;
    }

    // 打包 KERB_INTERACTIVE_UNLOCK_LOGON 交给 LSA 完成解锁。
    KERB_INTERACTIVE_UNLOCK_LOGON kiul;
    HRESULT hr = KerbInteractiveUnlockLogonInit(
        domain.c_str(), account.c_str(), password.c_str(), _cpus, &kiul);
    if (SUCCEEDED(hr))
    {
        BYTE* rgb = nullptr;
        DWORD cb = 0;
        hr = KerbInteractiveUnlockLogonPack(kiul, &rgb, &cb);
        if (SUCCEEDED(hr))
        {
            ULONG ulAuthPackage = 0;
            hr = RetrieveNegotiateAuthPackage(&ulAuthPackage);
            EnterCriticalSection(&_cs);
            if (SUCCEEDED(hr) && _epoch == epoch && (_selected || _defaultOffered) && _CanUseResultLocked())
            {
                pcpcs->ulAuthenticationPackage = ulAuthPackage;
                pcpcs->clsidCredentialProvider = CLSID_FaceHelloProvider;
                pcpcs->rgbSerialization = rgb;
                pcpcs->cbSerialization = cb;
                *pcpgsr = CPGSR_RETURN_CREDENTIAL_FINISHED; // 交给 LogonUI 提交
                if (!_automaticRun || !_selected) _ClearResultLocked();
            }
            else
            {
                SecureZeroMemory(rgb, cb);
                CoTaskMemFree(rgb);
            }
            LeaveCriticalSection(&_cs);
        }
    }

    if (!password.empty())
    {
        SecureZeroMemory(&password[0], password.size() * sizeof(wchar_t));
    }
    _autoLogon->Clear(this, epoch);
    if (FAILED(hr))
    {
        EnterCriticalSection(&_cs);
        if (_epoch == epoch) _ClearResultLocked();
        LeaveCriticalSection(&_cs);
        _ReportFail(_L(L"构造登录凭据失败", L"Failed to build sign-in credential"),
                    ppwszOptionalStatusText, pcpsiOptionalStatusIcon);
    }
    return S_OK;
}

IFACEMETHODIMP CFaceCredential::ReportResult(
    NTSTATUS ntsStatus, NTSTATUS ntsSubstatus,
    PWSTR* ppwszOptionalStatusText,
    CREDENTIAL_PROVIDER_STATUS_ICON* pcpsiOptionalStatusIcon)
{
    EnterCriticalSection(&_cs);
    if (_autoLogon) _autoLogon->Clear(this, _epoch);
    _ClearResultLocked();
    LeaveCriticalSection(&_cs);
    *ppwszOptionalStatusText = nullptr;
    *pcpsiOptionalStatusIcon = CPSI_NONE;
    if (ntsStatus < 0)
    {
        wchar_t message[160];
        StringCchPrintfW(message, ARRAYSIZE(message),
            _L(L"Windows 拒绝了此次登录 (0x%08X)。请使用密码或 PIN。",
               L"Windows rejected this sign-in (0x%08X). Use your password or PIN."),
            static_cast<unsigned>(ntsSubstatus < 0 ? ntsSubstatus : ntsStatus));
        _ReportFail(message, ppwszOptionalStatusText, pcpsiOptionalStatusIcon);
    }
    return S_OK;
}

// ---- 以下字段类型在本磁贴用不到,统一返回 E_NOTIMPL ----
IFACEMETHODIMP CFaceCredential::GetCheckboxValue(DWORD, BOOL*, PWSTR*) { return E_NOTIMPL; }
IFACEMETHODIMP CFaceCredential::GetComboBoxValueCount(DWORD, DWORD*, DWORD*) { return E_NOTIMPL; }
IFACEMETHODIMP CFaceCredential::GetComboBoxValueAt(DWORD, DWORD, PWSTR*) { return E_NOTIMPL; }
IFACEMETHODIMP CFaceCredential::SetStringValue(DWORD, PCWSTR) { return E_NOTIMPL; }
IFACEMETHODIMP CFaceCredential::SetCheckboxValue(DWORD, BOOL) { return E_NOTIMPL; }
IFACEMETHODIMP CFaceCredential::SetComboBoxSelectedValue(DWORD, DWORD) { return E_NOTIMPL; }
IFACEMETHODIMP CFaceCredential::CommandLinkClicked(DWORD) { return E_NOTIMPL; }
