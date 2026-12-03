#pragma once

#include "PipeClient.h"
#include <winrt/base.h>

namespace PipeClient
{
    // The caller owns the connected pipe and has already verified the server identity.
    inline bool Transact(HANDLE pipe, std::string request, std::string& reply, ULONGLONG deadline)
    {
        DWORD mode = PIPE_READMODE_MESSAGE;
        if (!SetNamedPipeHandleState(pipe, &mode, nullptr, nullptr)) return false;
        winrt::handle event{CreateEventW(nullptr, TRUE, FALSE, nullptr)};
        if (!event || !RemainingMs(deadline)) return false;
        OVERLAPPED op{};
        op.hEvent = event.get();
        reply.resize(65536);
        DWORD size = 0;
        if (!TransactNamedPipe(pipe, request.data(), static_cast<DWORD>(request.size()),
                               reply.data(), static_cast<DWORD>(reply.size()), &size, &op))
        {
            if (GetLastError() != ERROR_IO_PENDING) return false;
            if (WaitForSingleObject(op.hEvent, RemainingMs(deadline)) != WAIT_OBJECT_0)
            {
                CancelIoEx(pipe, &op);
                // Wait for the kernel to release the buffers, including if completion raced cancellation.
                GetOverlappedResult(pipe, &op, &size, TRUE);
                return false;
            }
        }
        if (!GetOverlappedResult(pipe, &op, &size, FALSE)) return false;
        reply.resize(size);
        return size != 0 && RemainingMs(deadline) != 0;
    }
}
