#include "LocalAccount.h"
#include <sddl.h>
#include <lmcons.h>

bool LocalAccountForSid(const std::wstring& text, std::wstring& account, std::wstring& domain)
{
    PSID sid = nullptr;
    if (text.compare(0, 9, L"S-1-5-21-") != 0 || !ConvertStringSidToSidW(text.c_str(), &sid))
        return false;
    wchar_t name[UNLEN + 1]{}, authority[MAX_COMPUTERNAME_LENGTH + 1]{}, computer[MAX_COMPUTERNAME_LENGTH + 1]{};
    DWORD n = ARRAYSIZE(name), d = ARRAYSIZE(authority), c = ARRAYSIZE(computer);
    SID_NAME_USE kind{};
    const bool local = LookupAccountSidW(nullptr, sid, name, &n, authority, &d, &kind)
        && kind == SidTypeUser && GetComputerNameW(computer, &c)
        && CompareStringOrdinal(authority, -1, computer, -1, TRUE) == CSTR_EQUAL;
    LocalFree(sid);
    if (local)
    {
        account = name;
        domain = computer;
    }
    return local;
}
