"""仅从显式配置、PATH 或 SUMO_HOME 发现 netconvert。"""
import os
import shutil
from pathlib import Path


def find_binary(binary: str, sumo_home: str = "") -> Path:
    configured = Path(binary).expanduser()
    if configured.is_absolute() or configured.parent != Path("."):
        candidates = [configured]
        if not configured.suffix:
            candidates.append(configured.with_suffix(".exe"))
    else:
        candidates = []
        found = shutil.which(binary)
        homes = [sumo_home, os.environ.get("SUMO_HOME", "")]
        for home in filter(None, homes):
            for name in (binary, f"{binary}.exe") if not binary.endswith(".exe") else (binary,):
                candidates.append(Path(home) / "bin" / name)
                candidates.append(Path(home) / name)
        if found:
            # 显式 sumo_home 必须优先于系统 PATH 中的其他版本。
            if sumo_home:
                candidates.insert(4 if not binary.endswith(".exe") else 2, Path(found))
            else:
                candidates.insert(0, Path(found))
    for candidate in candidates:
        if candidate.is_file() and (os.name != "nt" or candidate.suffix.lower() == ".exe"):
            return candidate.resolve()
    raise RuntimeError(f"找不到 {binary} 可执行文件，请配置 sumo_home、SUMO_HOME 或 PATH")


def find_netconvert(binary: str = "netconvert", sumo_home: str = "") -> Path:
    try:
        return find_binary(binary, sumo_home)
    except RuntimeError as exc:
        raise RuntimeError("找不到 netconvert 可执行文件，请配置 netconvert_binary、sumo_home、SUMO_HOME 或 PATH") from exc
