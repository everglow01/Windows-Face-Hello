#include "PipeClient.h"
#include <winrt/Windows.Data.Json.h>
#include <winrt/Windows.Foundation.Collections.h>

namespace
{
using namespace winrt::Windows::Data::Json;

bool ValidId(const std::wstring& id)
{
    return id.size() == 32 && id.find_first_not_of(L"0123456789abcdef") == std::wstring::npos;
}

JsonObject Request(PCWSTR cmd, const std::wstring& sid, const std::wstring& id = {})
{
    JsonObject request;
    request.Insert(L"cmd", JsonValue::CreateStringValue(cmd));
    request.Insert(L"target_sid", JsonValue::CreateStringValue(sid));
    if (!id.empty()) request.Insert(L"scan_id", JsonValue::CreateStringValue(id));
    return request;
}

bool Exchange(const std::wstring& request, JsonObject& response, std::wstring& reason, ULONGLONG deadline)
{
    std::wstring raw;
    if (!PipeClient::Call(request, raw, deadline))
    {
        reason = raw;
        return false;
    }
    response = JsonObject::Parse(raw);
    if (!response.GetNamedBoolean(L"ok"))
    {
        reason = response.GetNamedString(L"reason", L"Scan rejected");
        return false;
    }
    return true;
}
}

bool PipeClient::AuthStart(const std::wstring& sid, std::wstring& scanId, std::wstring& reason, ULONGLONG deadline)
{
    try
    {
        JsonObject reply{nullptr};
        if (!Exchange(LR"({"cmd":"ping","include_users":false})", reply, reason, deadline)) return false;
        bool supported = false;
        for (const auto& capability : reply.GetNamedArray(L"capabilities"))
            if (capability.GetString() == L"account_scans") supported = true;
        if (!supported) { reason = L"Update the FaceHello service"; return false; }
        if (!Exchange(Request(L"auth_start", sid).Stringify().c_str(), reply, reason, deadline)) return false;
        std::wstring id(reply.GetNamedString(L"scan_id"));
        if (reply.GetNamedString(L"target_sid") != sid || !ValidId(id) || reply.GetNamedBoolean(L"done"))
        {
            reason = L"Unexpected scan identity";
            return false;
        }
        scanId = std::move(id);
        return true;
    }
    catch (const winrt::hresult_error&) { reason = L"Incompatible FaceHello service"; return false; }
}

bool PipeClient::AuthPoll(const std::wstring& sid, const std::wstring& id, ScanResult& result, ULONGLONG deadline)
{
    try
    {
        JsonObject reply{nullptr};
        if (!Exchange(Request(L"auth_poll", sid, id).Stringify().c_str(), reply, result.reason, deadline)) return false;
        if (reply.GetNamedString(L"target_sid") != sid || reply.GetNamedString(L"scan_id") != id)
            return false;
        result.done = reply.GetNamedBoolean(L"done");
        result.instruction = reply.GetNamedString(L"instruction");
        if (result.done)
        {
            result.success = reply.GetNamedBoolean(L"success");
            if (result.success)
            {
                result.user = reply.GetNamedString(L"user");
                if (result.user.empty() || result.user.find(L'\0') != std::wstring::npos) return false;
                if (reply.HasKey(L"secret_id"))
                {
                    result.secretId = reply.GetNamedString(L"secret_id");
                    if (!ValidId(result.secretId)) return false;
                }
            }
            else result.reason = reply.GetNamedString(L"reason");
        }
        return true;
    }
    catch (const winrt::hresult_error&) { return false; }
}

void PipeClient::AuthCancel(const std::wstring& sid, const std::wstring& id)
{
    try
    {
        std::wstring ignored;
        Call(Request(L"auth_cancel", sid, id).Stringify().c_str(), ignored, GetTickCount64() + kRequestTimeoutMs);
    }
    catch (const winrt::hresult_error&) {}
}
