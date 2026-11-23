"""PCM format and decoder used by the live producer and consumer."""
import shutil

RATE = 16000


def ffmpeg() -> str:
    found = shutil.which("ffmpeg")
    if found:
        return found
    import static_ffmpeg
    static_ffmpeg.add_paths()
    return shutil.which("ffmpeg") or "ffmpeg"
