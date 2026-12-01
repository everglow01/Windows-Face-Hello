#pragma once

#include <windows.h>
#include <credentialprovider.h>
#include <ctxtcall.h>
#include <string>
#include "common.h"

class AutoLogonBridge;

// 单个「刷脸」磁贴。
class CFaceCredential : public ICredentialProviderCredential2
{
public:
    // IUnknown
    IFACEMETHODIMP_(ULONG) AddRef();
    IFACEMETHODIMP_(ULONG) Release();
    IFACEMETHODIMP QueryInterface(REFIID riid, void** ppv);

    // ICredentialProviderCredential
    IFACEMETHODIMP Advise(ICredentialProviderCredentialEvents* pcpce);
    IFACEMETHODIMP UnAdvise();
    IFACEMETHODIMP SetSelected(BOOL* pbAutoLogon);
    IFACEMETHODIMP SetDeselected();
    IFACEMETHODIMP GetFieldState(DWORD dwFieldID,
        CREDENTIAL_PROVIDER_FIELD_STATE* pcpfs,
        CREDENTIAL_PROVIDER_FIELD_INTERACTIVE_STATE* pcpfis);
    IFACEMETHODIMP GetStringValue(DWORD dwFieldID, PWSTR* ppwsz);
    IFACEMETHODIMP GetBitmapValue(DWORD dwFieldID, HBITMAP* phbmp);
    IFACEMETHODIMP GetCheckboxValue(DWORD dwFieldID, BOOL* pbChecked, PWSTR* ppwszLabel);
    IFACEMETHODIMP GetComboBoxValueCount(DWORD dwFieldID, DWORD* pcItems, DWORD* pdwSelectedItem);
    IFACEMETHODIMP GetComboBoxValueAt(DWORD dwFieldID, DWORD dwItem, PWSTR* ppwszItem);
    IFACEMETHODIMP GetSubmitButtonValue(DWORD dwFieldID, DWORD* pdwAdjacentTo);
    IFACEMETHODIMP SetStringValue(DWORD dwFieldID, PCWSTR pwz);
    IFACEMETHODIMP SetCheckboxValue(DWORD dwFieldID, BOOL bChecked);
    IFACEMETHODIMP SetComboBoxSelectedValue(DWORD dwFieldID, DWORD dwSelectedItem);
    IFACEMETHODIMP CommandLinkClicked(DWORD dwFieldID);
    IFACEMETHODIMP GetSerialization(
        CREDENTIAL_PROVIDER_GET_SERIALIZATION_RESPONSE* pcpgsr,
        CREDENTIAL_PROVIDER_CREDENTIAL_SERIALIZATION* pcpcs,
        PWSTR* ppwszOptionalStatusText,
        CREDENTIAL_PROVIDER_STATUS_ICON* pcpsiOptionalStatusIcon);
    IFACEMETHODIMP ReportResult(NTSTATUS ntsStatus, NTSTATUS ntsSubstatus,
        PWSTR* ppwszOptionalStatusText,
        CREDENTIAL_PROVIDER_STATUS_ICON* pcpsiOptionalStatusIcon);

    IFACEMETHODIMP GetUserSid(PWSTR* sid);
    HRESULT Initialize(CREDENTIAL_PROVIDER_USAGE_SCENARIO cpus, AutoLogonBridge* autoLogon,
                       const std::wstring& sid);
    void Retire();
    void SetSignInState(bool visible, bool ended);
    bool HasReadyResult();
    bool OfferDefault();
    CFaceCredential();

private:
    ~CFaceCredential();

    enum class AuthState { Idle, Running, Success, Failed };
    enum class StartMode { Manual, SignIn };

    static StartMode _ReadStartMode();

    // 锁屏刷脸最多尝试次数;用尽退回密码。
    static const int kMaxFaceAttempts = 3;

    void _StartAuthThread(bool automatic = false, ULONGLONG expectedEpoch = 0);
    void _StartHotkeyThread();
    bool _CanUseResultLocked();
    bool _CurrentLocked(ULONGLONG epoch);
    bool _Running(ULONGLONG epoch);
    void _ClearResultLocked();
    void _LaunchThread(bool hotkey, ULONGLONG epoch);
    void _AuthLoop(ULONGLONG epoch);
    void _HotkeyLoop(ULONGLONG epoch);
    void _SetStatus(PCWSTR text, ULONGLONG epoch, bool notify = false);
    void _OnScanFailed(const std::wstring& reason, ULONGLONG epoch);
    PCWSTR _L(PCWSTR zh, PCWSTR en) const { return _en ? en : zh; }  // 按 lang.txt 选中/英文

    LONG _cRef;
    bool _en;  // 界面语言:读 C:\ProgramData\FaceHello\lang.txt,内容 "en" 为真,否则中文
    CREDENTIAL_PROVIDER_USAGE_SCENARIO _cpus;
    AutoLogonBridge* _autoLogon;
    ICredentialProviderCredentialEvents* _pCredProvCredentialEvents;
    IContextCallback* _uiContext = nullptr;
    PWSTR _rgFieldStrings[FFI_NUM_FIELDS]; // 各文本字段当前内容(CoTaskMem)

    CRITICAL_SECTION _cs;          // 保护 _authState/_authUser/状态字段/events 调用
    std::wstring _sid;
    ULONGLONG _epoch = 0;
    ULONGLONG _hotkeyEpoch = 0;
    bool _retired = false;
    AuthState _authState;
    std::wstring _authUser;        // 认证通过的账户名(供 GetSerialization)
    std::wstring _secretId;
    int _failCount;               // 已失败的刷脸次数(达 kMaxFaceAttempts 后停止重试,退回密码)
    int _hotkeyVk;
    StartMode _startMode = StartMode::Manual;
    bool _selected = false;
    bool _signInVisible = false;
    bool _defaultOffered = false;    // Windows was offered this exact tile for submission.
    bool _automaticRun = false;
    ULONGLONG _automaticResultUntil = 0;
};
