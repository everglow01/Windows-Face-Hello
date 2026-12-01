#include "PipeClient.h"

#include <vector>

namespace
{
// 须与 face_hello/config.py 的 PIPE_NAME 一致(跨语言契约)。
constexpr wchar_t kPipeName[] = L"\\\\.\\pipe\\FaceHello";
constexpr DWORD kBufSize = 65536;

bool IsPipeServerLocalSystem(HANDLE hPipe)
{
    ULONG serverPid = 0;
    if (!GetNamedPipeServerProcessId(hPipe, &serverPid) || serverPid == 0)
    {
        return false;
    }

    HANDLE process = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, FALSE, serverPid);
    if (process == nullptr)
    {
        return false;
    }

    HANDLE token = nullptr;
    bool isLocalSystem = false;
    if (OpenProcessToken(process, TOKEN_QUERY, &token))
    {
        DWORD size = 0;
        GetTokenInformation(token, TokenUser, nullptr, 0, &size);
        if (GetLastError() == ERROR_INSUFFICIENT_BUFFER && size >= sizeof(TOKEN_USER))
        {
            std::vector<BYTE> buffer(size);
            if (GetTokenInformation(token, TokenUser, buffer.data(), size, &size))
            {
                const auto* user = reinterpret_cast<const TOKEN_USER*>(buffer.data());
                isLocalSystem = IsValidSid(user->User.Sid)
                    && IsWellKnownSid(user->User.Sid, WinLocalSystemSid);
            }
        }
        CloseHandle(token);
    }
    CloseHandle(process);
    return isLocalSystem;
}

std::string WideToUtf8(const std::wstring& w)
{
    if (w.empty()) { return {}; }
    int n = WideCharToMultiByte(CP_UTF8, 0, w.c_str(), static_cast<int>(w.size()),
                                nullptr, 0, nullptr, nullptr);
    std::string s(static_cast<size_t>(n), '\0');
    WideCharToMultiByte(CP_UTF8, 0, w.c_str(), static_cast<int>(w.size()),
                        s.data(), n, nullptr, nullptr);
    return s;
}

std::wstring Utf8ToWide(const char* p, int len)
{
    if (len <= 0) { return {}; }
    int n = MultiByteToWideChar(CP_UTF8, 0, p, len, nullptr, 0);
    std::wstring w(static_cast<size_t>(n), L'\0');
    MultiByteToWideChar(CP_UTF8, 0, p, len, w.data(), n);
    return w;
}
} // namespace

bool PipeClient::Call(const std::wstring& jsonRequest, std::wstring& outResponse)
{
    // 连接管道,带重试。服务是单实例串行管道,每应答完一个请求就重建实例,
    // 期间有瞬时空窗(CreateFile 报 FILE_NOT_FOUND);异步轮询紧挨着发,极易撞上。
    // 故对 BUSY(实例都占用)和 FILE_NOT_FOUND(实例正在重建)都短暂重试,
    // 总计约 3 秒,既跨过空窗,也容忍服务刚启动还在建首个实例。
    HANDLE hPipe = INVALID_HANDLE_VALUE;
    for (int attempt = 0; attempt < 30; ++attempt)
    {
        hPipe = CreateFileW(kPipeName, GENERIC_READ | GENERIC_WRITE, 0, nullptr,
                            OPEN_EXISTING, 0, nullptr);
        if (hPipe != INVALID_HANDLE_VALUE)
        {
            break;
        }
        const DWORD err = GetLastError();
        if (err == ERROR_PIPE_BUSY)
        {
            WaitNamedPipeW(kPipeName, 100);
        }
        else if (err == ERROR_FILE_NOT_FOUND)
        {
            Sleep(100);  // 服务正在重建实例的空窗,稍等重试
        }
        else
        {
            break;  // 其他错误不重试
        }
    }
    if (hPipe == INVALID_HANDLE_VALUE)
    {
        outResponse = L"auth service not running";
        return false;
    }
    if (!IsPipeServerLocalSystem(hPipe))
    {
        CloseHandle(hPipe);
        outResponse = L"auth service identity verification failed";
        return false;
    }

    // 切到消息读模式,与服务端 PIPE_TYPE_MESSAGE 一致(一次请求一条消息)。
    DWORD mode = PIPE_READMODE_MESSAGE;
    SetNamedPipeHandleState(hPipe, &mode, nullptr, nullptr);

    bool ok = false;
    const std::string req = WideToUtf8(jsonRequest);
    DWORD written = 0;
    if (WriteFile(hPipe, req.data(), static_cast<DWORD>(req.size()), &written, nullptr))
    {
        std::string buf(kBufSize, '\0');
        DWORD read = 0;
        if (ReadFile(hPipe, buf.data(), kBufSize, &read, nullptr) && read > 0)
        {
            outResponse = Utf8ToWide(buf.data(), static_cast<int>(read));
            ok = true;
        }
        else
        {
            outResponse = L"no response from service";
        }
    }
    else
    {
        outResponse = L"failed to send request";
    }

    CloseHandle(hPipe);
    return ok;
}
