from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Settings:
    root_dir: Path
    web_dir: Path
    runtime_dir: Path
    output_dir: Path
    db_path: Path
    audio_cache_dir: Path
    transcripts_ir_dir: Path
    tmp_dir: Path
    chrome_profile_dir: Path
    log_path: Path
    legacy_v1_dir: Path
    host: str = "127.0.0.1"
    port: int = 8790
    cdp_port: int = 9224

    def ensure_dirs(self) -> None:
        for directory in (
            self.runtime_dir,
            self.output_dir,
            self.audio_cache_dir,
            self.transcripts_ir_dir,
            self.tmp_dir,
            self.chrome_profile_dir,
        ):
            directory.mkdir(parents=True, exist_ok=True)


def load_settings() -> Settings:
    root_dir = Path(__file__).resolve().parents[1]
    runtime_dir = Path(os.environ.get("BTQ_V2_RUNTIME_DIR", str(root_dir / "runtime"))).expanduser().resolve()
    output_dir = Path(os.environ.get("BTQ_V2_OUTPUT_DIR", str(root_dir / "output"))).expanduser().resolve()
    legacy_v1_dir = Path(os.environ.get("BTQ_V1_DIR", str(Path.home() / "B-TQ"))).expanduser().resolve()
    port = int(os.environ.get("BTQ_V2_PORT", "8790"))
    cdp_port = int(os.environ.get("BTQ_V2_CDP_PORT", "9224"))

    settings = Settings(
        root_dir=root_dir,
        web_dir=root_dir / "web",
        runtime_dir=runtime_dir,
        output_dir=output_dir,
        db_path=runtime_dir / "btq.db",
        audio_cache_dir=runtime_dir / "audio_cache",
        transcripts_ir_dir=runtime_dir / "transcripts_ir",
        tmp_dir=runtime_dir / "tmp",
        chrome_profile_dir=runtime_dir / "chrome-tingwu-profile",
        log_path=runtime_dir / "server.log",
        legacy_v1_dir=legacy_v1_dir,
        port=port,
        cdp_port=cdp_port,
    )
    settings.ensure_dirs()
    return settings
