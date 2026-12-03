#pragma once

#include <windows.h>
#include <string>

// 认证服务的命名管道客户端(对应 Python 的 scripts/auth_client.py)。
// 在锁屏的 SYSTEM 上下文里被 CP 调用,向 \\.\pipe\FaceHello 发 JSON 请求。
namespace PipeClient
{
    constexpr DWORD kRequestTimeoutMs = 3000;
    inline DWORD RemainingMs(ULONGLONG deadline)
    {
        const auto now = GetTickCount64();
        return now < deadline ? static_cast<DWORD>(deadline - now) : 0;
    }
    // 发一条 JSON 请求,成功返回 true 且 outResponse 为响应 JSON(已转宽字符);
    // 失败(服务未启动/忙/无响应)返回 false,outResponse 为原因文案。
    bool Call(const std::wstring& jsonRequest, std::wstring& outResponse, ULONGLONG deadline);

    struct ScanResult
    {
        bool done = false;
        bool success = false;
        std::wstring instruction, user, secretId, reason;
    };
    bool AuthStart(const std::wstring& sid, std::wstring& scanId, std::wstring& reason, ULONGLONG deadline);
    bool AuthPoll(const std::wstring& sid, const std::wstring& scanId, ScanResult& result, ULONGLONG deadline);
    void AuthCancel(const std::wstring& sid, const std::wstring& scanId);
}
