#pragma once

#include <windows.h>
#include <string>

// 认证服务的命名管道客户端(对应 Python 的 scripts/auth_client.py)。
// 在锁屏的 SYSTEM 上下文里被 CP 调用,向 \\.\pipe\FaceHello 发 JSON 请求。
namespace PipeClient
{
    // 发一条 JSON 请求,成功返回 true 且 outResponse 为响应 JSON(已转宽字符);
    // 失败(服务未启动/忙/无响应)返回 false,outResponse 为原因文案。
    bool Call(const std::wstring& jsonRequest, std::wstring& outResponse);

    struct ScanResult
    {
        bool done = false;
        bool success = false;
        std::wstring instruction, user, secretId, reason;
    };
    bool AuthStart(const std::wstring& sid, std::wstring& scanId, std::wstring& reason);
    bool AuthPoll(const std::wstring& sid, const std::wstring& scanId, ScanResult& result);
    void AuthCancel(const std::wstring& sid, const std::wstring& scanId);
}
