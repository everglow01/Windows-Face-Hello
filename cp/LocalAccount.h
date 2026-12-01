#pragma once
#include <windows.h>
#include <string>

// Resolve the SID supplied by LogonUI to the current local SAM account.
bool LocalAccountForSid(const std::wstring& sid, std::wstring& account, std::wstring& domain);
