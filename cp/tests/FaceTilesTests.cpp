// Exercise the real provider, worker and JSON protocol in a COM apartment.
// Only account lookup, pipe transport and credential storage are test doubles.
#include <windows.h>
#include <shlwapi.h>
#include <winrt/Windows.Data.Json.h>
#include <atomic>
#include <iostream>
#include <functional>
#include <stdexcept>
#include <string_view>
#include <thread>
#include "CFaceProvider.h"
#include "PipeClient.h"
#include "PipeTransaction.h"
#include "CredVault.h"
#include "LocalAccount.h"
#include <initguid.h>
#include "guid.h"

using winrt::com_ptr;
using winrt::check_hresult;
using winrt::Windows::Data::Json::JsonObject;
const std::wstring home = L"S-1-5-21-1-2-3-1001", work = L"S-1-5-21-1-2-3-1002";
const std::wstring id(32, L'a'), key(32, L'c');
std::atomic<int> starts{}, polls{}, cancels{}, dllRefs{};
std::atomic<bool> hold{}, wrongEcho{}, wrongUser{}, oldService{}, renamed{};
std::wstring credentialUser, credentialKey;
void DllAddRef() { ++dllRefs; }
void DllRelease() { --dllRefs; }
void require(bool yes, const char* message) { if (!yes) throw std::runtime_error(message); }

bool LocalAccountForSid(const std::wstring& sid, std::wstring& user, std::wstring& domain)
{
    if (sid != home && sid != work) return false;
    domain = L"TEST";
    user = sid == home ? L"Home" : renamed ? L"Renamed" : L"Work";
    return true;
}

bool CredVault::RetrievePassword(const std::wstring& user, const std::wstring& secret, std::wstring& password)
{
    credentialUser = user;
    credentialKey = secret;
    password = L"fixture";
    return true;
}

bool PipeClient::Call(const std::wstring& raw, std::wstring& reply, ULONGLONG deadline)
{
    require(RemainingMs(deadline) <= kRequestTimeoutMs, "Request exceeded its pipe budget");
    auto request = JsonObject::Parse(raw);
    auto cmd = request.GetNamedString(L"cmd");
    if (cmd == L"ping")
    {
        if (request.GetNamedBoolean(L"include_users", true)) return false;
        reply = oldService ? LR"({"ok":true})" : LR"({"ok":true,"capabilities":["account_scans"]})";
        return true;
    }
    std::wstring sid(request.GetNamedString(L"target_sid"));
    const std::wstring token = sid == home ? std::wstring(32, L'b') : id;
    reply = L"{\"ok\":true,\"target_sid\":\"" + sid + L"\",\"scan_id\":\""
        + ((wrongEcho && cmd == L"auth_poll") ? std::wstring(32, L'd') : token) + L"\",";
    if (cmd == L"auth_start") { ++starts; reply += LR"("done":false})"; return true; }
    if (request.GetNamedString(L"scan_id") != token) return false;
    if (cmd == L"auth_cancel") { ++cancels; reply += LR"("done":true})"; return true; }
    if (cmd != L"auth_poll") return false;
    ++polls;
    if (hold) reply += LR"("done":false,"instruction":"Look forward"})";
    else
    {
        reply += L"\"done\":true,\"instruction\":\"OK\",\"success\":true,\"user\":\"";
        reply += (sid == work && !wrongUser) ? L"Work\"" : L"Home\"";
        if (sid == work) reply += L",\"secret_id\":\"" + key + L"\"";
        reply += L"}";
    }
    return true;
}

struct User : winrt::implements<User, ICredentialProviderUser>
{
    explicit User(std::wstring value) : sid(std::move(value)) {}
    std::wstring sid;
    HRESULT STDMETHODCALLTYPE GetSid(PWSTR* out) noexcept final { return SHStrDupW(sid.c_str(), out); }
    HRESULT STDMETHODCALLTYPE GetProviderID(GUID*) noexcept final { return E_NOTIMPL; }
    HRESULT STDMETHODCALLTYPE GetStringValue(REFPROPERTYKEY, PWSTR*) noexcept final { return E_NOTIMPL; }
    HRESULT STDMETHODCALLTYPE GetValue(REFPROPERTYKEY, PROPVARIANT*) noexcept final { return E_NOTIMPL; }
};

struct Users : winrt::implements<Users, ICredentialProviderUserArray>
{
    bool reversed = false;
    HRESULT STDMETHODCALLTYPE GetCount(DWORD* count) noexcept final { *count = 4; return S_OK; }
    HRESULT STDMETHODCALLTYPE GetAt(DWORD i, ICredentialProviderUser** out) noexcept final
    {
        const std::wstring sids[] = {home, L"", work, home};
        if (i >= ARRAYSIZE(sids)) return E_INVALIDARG;
        winrt::make_self<User>(sids[reversed ? (i + 2) % ARRAYSIZE(sids) : i]).as<ICredentialProviderUser>().copy_to(out);
        return S_OK;
    }
    HRESULT STDMETHODCALLTYPE SetProviderFilter(REFGUID) noexcept final { return E_NOTIMPL; }
    HRESULT STDMETHODCALLTYPE GetAccountOptions(CREDENTIAL_PROVIDER_ACCOUNT_OPTIONS*) noexcept final { return E_NOTIMPL; }
};

struct Events : winrt::implements<Events, ICredentialProviderEvents>
{
    std::function<void()> refresh;
    DWORD uiThread = GetCurrentThreadId();
    bool wrongThread = false;
    unsigned calls = 0;
    HRESULT STDMETHODCALLTYPE CredentialsChanged(UINT_PTR) noexcept final
    {
        wrongThread |= GetCurrentThreadId() != uiThread;
        ++calls;
        if (refresh) refresh();
        return S_OK;
    }
};

template<class F> void until(F condition, DWORD timeoutMs = 5000)
{
    const auto deadline = GetTickCount64() + timeoutMs;
    while (!condition())
    {
        MSG msg;
        while (PeekMessageW(&msg, nullptr, 0, 0, PM_REMOVE)) DispatchMessageW(&msg);
        require(GetTickCount64() < deadline, "Worker or apartment callback timed out");
        MsgWaitForMultipleObjects(0, nullptr, FALSE, 10, QS_ALLINPUT);
    }
}

bool submit(ICredentialProviderCredential* tile)
{
    CREDENTIAL_PROVIDER_GET_SERIALIZATION_RESPONSE state;
    CREDENTIAL_PROVIDER_CREDENTIAL_SERIALIZATION data{};
    PWSTR text = nullptr;
    CREDENTIAL_PROVIDER_STATUS_ICON icon;
    check_hresult(tile->GetSerialization(&state, &data, &text, &icon));
    CoTaskMemFree(text);
    if (data.rgbSerialization) SecureZeroMemory(data.rgbSerialization, data.cbSerialization);
    CoTaskMemFree(data.rgbSerialization);  // Never submit the test blob to Windows.
    return state == CPGSR_RETURN_CREDENTIAL_FINISHED;
}

void testPipeTransaction(bool respond)
{
    const auto name = L"\\\\.\\pipe\\FaceHelloTest-" + std::to_wstring(GetCurrentProcessId());
    winrt::handle server{CreateNamedPipeW(name.c_str(), PIPE_ACCESS_DUPLEX,
        PIPE_TYPE_MESSAGE | PIPE_READMODE_MESSAGE, 1, 4096, 4096, 0, nullptr)};
    require(server.get() != INVALID_HANDLE_VALUE, "Could not create isolated test pipe");
    winrt::handle client{CreateFileW(name.c_str(), GENERIC_READ | GENERIC_WRITE, 0, nullptr,
        OPEN_EXISTING, FILE_FLAG_OVERLAPPED, nullptr)};
    require(client.get() != INVALID_HANDLE_VALUE, "Could not open isolated test pipe");
    winrt::handle release{CreateEventW(nullptr, TRUE, FALSE, nullptr)};
    std::thread peer([&] {
        DWORD count;
        char request[16];
        if (ReadFile(server.get(), request, sizeof(request), &count, nullptr)
            && (respond || WaitForSingleObject(release.get(), 2000) == WAIT_TIMEOUT))
            WriteFile(server.get(), "pong", 4, &count, nullptr);
    });
    std::string reply;
    const auto start = GetTickCount64();
    const bool ok = PipeClient::Transact(client.get(), "ping", reply, start + (respond ? 3000 : 150));
    const auto elapsed = GetTickCount64() - start;
    SetEvent(release.get());
    client.close();
    peer.join();
    if (respond) require(ok && reply == "pong", "Lost a valid pipe response");
    else require(!ok && elapsed >= 150 && elapsed < 2000, "Pipe request did not honor its deadline");
}

void run(bool testScanTimeout)
{
    com_ptr<ICredentialProvider> provider;
    check_hresult(CFaceProvider_CreateInstance(IID_PPV_ARGS(provider.put())));
    auto arrays = provider.as<ICredentialProviderSetUserArray>();
    auto users = winrt::make_self<Users>();
    check_hresult(arrays->SetUserArray(users.get()));  // Also valid before SetUsageScenario.
    check_hresult(provider->SetUsageScenario(CPUS_LOGON, 0));
    DWORD count, index;
    BOOL automatic;
    auto enumerate = [&] { check_hresult(provider->GetCredentialCount(&count, &index, &automatic)); };
    enumerate();
    require(count == 2 && !automatic, "Only distinct local SIDs should be enumerated");
    com_ptr<ICredentialProviderCredential> a, b;
    check_hresult(provider->GetCredentialAt(0, a.put()));
    check_hresult(provider->GetCredentialAt(1, b.put()));
    auto events = winrt::make_self<Events>();
    check_hresult(provider->Advise(events.get(), 0));
    PWSTR sid = nullptr;
    check_hresult(b.as<ICredentialProviderCredential2>()->GetUserSid(&sid));
    require(sid && work == sid, "Wrong SID on second tile");
    CoTaskMemFree(sid);

    hold = true;
    if (testScanTimeout)
    {
        check_hresult(a->SetSelected(&automatic));
        credentialUser.clear();
        require(!submit(a.get()), "Expected a fresh scan");
        until([] { return cancels > 0; }, 125000);
        enumerate();
        require(polls > 1 && !automatic && credentialUser.empty(), "Pending scan reached sign-in");
        check_hresult(a->SetDeselected());
        starts = 0;
        cancels = 0;
        polls = 0;
        std::cout << "PASS: pending scan timed out and canceled without sign-in\n";
    }
    check_hresult(a->SetSelected(&automatic));
    require(!submit(a.get()), "First press should start a scan");
    until([] { return polls > 0; });
    check_hresult(a->SetDeselected());
    check_hresult(b->SetSelected(&automatic));
    require(!submit(b.get()), "Switch reused an old result");
    until([] { return starts == 2 && cancels >= 1; });
    BOOL sameTile = FALSE;
    events->refresh = [&] {
        b->SetDeselected();
        b->SetSelected(&sameTile);
    };
    hold = false;
    until([&] { enumerate(); return automatic && events->calls; });
    require(sameTile && !events->wrongThread, "Same-tile refresh lost the result or ran outside the UI apartment");
    events->refresh = {};
    require(index == 1 && !submit(a.get()), "Autologon selected the wrong tile");
    // LogonUI can process the notification after CredentialsChanged has returned,
    // detach the old view, then submit the enumerated default without SetSelected.
    // Reordering the Windows user list must preserve the live credential objects.
    users->reversed = true;
    check_hresult(arrays->SetUserArray(users.get()));
    check_hresult(b->UnAdvise());
    enumerate();
    require(automatic && index == 1, "Deferred refresh lost the recognized account");
    check_hresult(b->SetDeselected());
    require(submit(b.get()) && credentialUser == L"Work" && credentialKey == key, "Wrong linked credential");

    check_hresult(b->SetDeselected());
    check_hresult(a->SetSelected(&automatic));
    require(!submit(a.get()), "Prior scan was reused");
    until([&] { enumerate(); return automatic != FALSE; });
    require(index == 0 && submit(a.get()) && credentialUser == L"Home" && credentialKey.empty(),
            "Wrong primary credential");

    require(!submit(a.get()), "Expected a fresh manual scan");
    until([&] { enumerate(); return automatic != FALSE; });
    check_hresult(a->SetDeselected());
    enumerate();  // Another sign-in option owns the view now.
    require(!automatic && !submit(a.get()), "A detached tile advertised or reused an old credential");
    check_hresult(b->SetSelected(&automatic));
    wrongUser = true;
    credentialUser.clear();
    require(!submit(b.get()), "Stale credential");
    until([&] {
        PWSTR text = nullptr;
        check_hresult(b->GetStringValue(FFI_STATUS, &text));
        std::wstring status(text);
        CoTaskMemFree(text);
        return status.find(L"Account mismatch") != status.npos || status.find(L"账户不匹配") != status.npos;
    });
    enumerate();
    require(!automatic && credentialUser.empty(), "Wrong service user triggered autologon");

    wrongUser = false;
    require(!submit(b.get()), "Expected retry after mismatch");
    until([&] { enumerate(); return automatic != FALSE; });
    renamed = true;
    require(!submit(b.get()) && credentialUser.empty(), "Renamed account reached credential storage");
    renamed = false;
    auto previousCalls = events->calls;
    events->refresh = [&] {
        b->SetDeselected();
        a->SetSelected(&automatic);
        a->SetDeselected();
        b->SetSelected(&automatic);
    };
    require(!submit(b.get()), "Expected a fresh scan");
    until([&] { return events->calls > previousCalls; });
    enumerate();
    require(!automatic && credentialUser.empty(), "Work -> Home -> Work revived a completed scan");
    events->refresh = {};

    wrongEcho = true;
    PipeClient::ScanResult result;
    require(!PipeClient::AuthPoll(work, id, result, GetTickCount64() + 3000), "Accepted an old scan ID");
    oldService = true;
    std::wstring unused, reason;
    int attempts = starts;
    require(!PipeClient::AuthStart(work, unused, reason, GetTickCount64() + 3000) && starts == attempts,
            "Downgraded to a global scan");
    check_hresult(arrays->SetUserArray(nullptr));
    enumerate();
    require(count == 0 && !automatic && !submit(b.get()), "Retired tile remained usable");
    provider->UnAdvise();
}

void localSignIn(CREDENTIAL_PROVIDER_USAGE_SCENARIO scenario)
{
    oldService = false;
    wrongEcho = false;
    com_ptr<ICredentialProvider> provider;
    check_hresult(CFaceProvider_CreateInstance(IID_PPV_ARGS(provider.put())));
    check_hresult(provider->SetUsageScenario(scenario, 0));
    auto users = winrt::make_self<Users>();
    auto arrays = provider.as<ICredentialProviderSetUserArray>();
    check_hresult(arrays->SetUserArray(users.get()));
    auto events = winrt::make_self<Events>();
    check_hresult(provider->Advise(events.get(), 0));
    auto display = provider.as<ICredentialProviderWithDisplayState>();
    DWORD count, index;
    BOOL automatic;
    auto enumerate = [&] { check_hresult(provider->GetCredentialCount(&count, &index, &automatic)); };
    enumerate();
    com_ptr<ICredentialProviderCredential> tile;
    check_hresult(provider->GetCredentialAt(0, tile.put()));
    check_hresult(tile->SetSelected(&automatic));
    const int before = starts;
    check_hresult(display->SetDisplayState(0x05)); // lock cover
    check_hresult(display->SetDisplayState(0x81)); // sign-in screen
    until([&] { return events->calls == 1; });
    check_hresult(tile->UnAdvise());
    enumerate();
    require(automatic && index == 0, "Delayed view refresh lost automatic sign-in");
    check_hresult(tile->SetDeselected());
    require(submit(tile.get()), "Windows could not submit the recognized default directly");
    PWSTR message = nullptr;
    CREDENTIAL_PROVIDER_STATUS_ICON icon;
    check_hresult(tile->ReportResult(static_cast<NTSTATUS>(0xC000006D),
        static_cast<NTSTATUS>(0xC000006A), &message, &icon));
    require(message && wcsstr(message, L"0xC000006A") && icon == CPSI_ERROR,
            "Windows rejection should show the reported cause");
    CoTaskMemFree(message);
    // Even a fresh tile for the same visible screen cannot rearm automatic scanning.
    check_hresult(arrays->SetUserArray(nullptr));
    check_hresult(arrays->SetUserArray(users.get()));
    enumerate();
    require(!automatic, "Windows rejection left an automatic submission pending");
    tile = nullptr;
    check_hresult(provider->GetCredentialAt(0, tile.put()));
    check_hresult(tile->SetSelected(&automatic));
    check_hresult(display->SetDisplayState(0x81));
    const auto settle = GetTickCount64() + 500;
    until([&] { return GetTickCount64() >= settle; });
    require(starts == before + 1 && events->calls == 1, "One sign-in screen started a second scan");
    check_hresult(display->SetDisplayState(0x05));
    check_hresult(display->SetDisplayState(0x81));
    until([&] { return events->calls == 2; });
    // A genuine deselection before Windows has accepted a default must revoke the result.
    check_hresult(tile->SetDeselected());
    check_hresult(tile->SetSelected(&automatic));
    enumerate();
    require(!automatic && starts == before + 2, "Deselection revived an unclaimed result");
    require(!submit(tile.get()), "Explicit retry reused the revoked result");
    until([&] { return events->calls == 3; });
    enumerate();
    require(automatic && submit(tile.get()) && starts == before + 3, "Explicit retry was blocked");
    provider->UnAdvise();
}

int main(int argc, char** argv)
{
    try
    {
        winrt::init_apartment(winrt::apartment_type::single_threaded);
        testPipeTransaction(true);
        testPipeTransaction(false);
        run(argc == 2 && std::string_view(argv[1]) == "--scan-timeout");
        until([] { return dllRefs == 0; });
        if (argc == 2 && std::string_view(argv[1]) == "--local-signin")
        {
            // Exercises the actual local console and the machine's sign-in trigger setting.
            localSignIn(CPUS_LOGON);
            localSignIn(CPUS_UNLOCK_WORKSTATION);
            until([] { return dllRefs == 0; });
            std::cout << "PASS: automatic logon and workstation unlock, delayed submit, retry and cover reset\n";
        }
        winrt::uninit_apartment();
        std::cout << "PASS: SID enumeration, account switch, cancellation, scoped results and serialization\n";
        return 0;
    }
    catch (const std::exception& e) { std::cerr << e.what() << '\n'; return 1; }
}
