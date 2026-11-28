"""Launch the packaged program in a disposable Windows profile and check startup."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path


def check_startup(executable: Path) -> None:
    executable = executable.resolve(strict=True)
    with tempfile.TemporaryDirectory(prefix="ctrl-package-") as directory:
        profile = Path(directory)
        data = profile / ".ctrltrans"
        data.mkdir()
        config = {key: {"enabled": False} for key in ("trigger", "ocr", "term", "tts")}
        (data / "config.json").write_text(json.dumps(config), encoding="utf-8")
        environment = dict(
            os.environ, USERPROFILE=directory, TEMP=directory, TMP=directory,
            USERNAME=f"ctrl-package-{uuid.uuid4().hex}", QT_QPA_PLATFORM="offscreen",
        )
        process = subprocess.Popen([str(executable)], cwd=executable.parent, env=environment)
        log = data / "logs" / "app.log"
        deadline = time.monotonic() + 30
        try:
            while process.poll() is None and time.monotonic() < deadline:
                if log.exists() and "application ready" in log.read_text(encoding="utf-8", errors="replace"):
                    if not (data / "data.db").exists():
                        raise RuntimeError("application reported startup without its database")
                    print("Packaged CtrlTranslate reached application startup.")
                    return
                time.sleep(0.1)
            details = log.read_text(encoding="utf-8", errors="replace")[-2000:] if log.exists() else "no app log"
            raise RuntimeError(f"packaged startup failed (exit={process.poll()}): {details}")
        finally:
            if process.poll() is None:
                process.terminate()
                process.wait(timeout=5)


if __name__ == "__main__":
    check_startup(Path(sys.argv[1]))
