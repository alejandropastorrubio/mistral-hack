"""Keep a media tool and its helpers inside the lifetime of the owning job."""
from __future__ import annotations

import asyncio
import contextlib
import os
import signal
from contextlib import asynccontextmanager


async def _stop(proc: asyncio.subprocess.Process) -> None:
    # yt-dlp can exit before its ffmpeg child. Signal the private group even if the leader has exited.
    def terminate(force=False):
        with contextlib.suppress(ProcessLookupError):
            if os.name == "posix":
                os.killpg(proc.pid, signal.SIGKILL if force else signal.SIGTERM)
            elif proc.returncode is None:
                if force:
                    proc.kill()
                else:
                    proc.terminate()

    terminate()
    # Drain pipes while waiting. A full progress pipe can otherwise block wait() indefinitely.
    drain = asyncio.create_task(proc.communicate())
    try:
        await asyncio.wait_for(asyncio.shield(drain), 2)
    except TimeoutError:
        pass
    finally:
        terminate(force=True)
        await drain


@asynccontextmanager
async def media_process(*cmd, **options):
    """Run without a shell. Cancellation during spawn still has to reap the new process."""
    spawn = asyncio.create_task(asyncio.create_subprocess_exec(*cmd, start_new_session=os.name == "posix", **options))
    try:
        proc = await asyncio.shield(spawn)
    except asyncio.CancelledError:
        await _stop(await spawn)
        raise
    try:
        yield proc
    except BaseException:
        await _stop(proc)
        raise
