"""SUMO Agent configuration; relative paths resolve against the backend root."""
from pathlib import Path

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_ROOT = Path(__file__).resolve().parents[1]
PROJECT_ROOT = BACKEND_ROOT.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=PROJECT_ROOT / '.env', env_file_encoding='utf-8', extra='ignore', hide_input_in_errors=True,
    )

    llm_model: str = ''
    llm_base_url: str = 'https://api.openai.com/v1'
    llm_api_key: str = Field(default='', repr=False)
    mylight_base_url: str = ''
    mylight_api_key: str = Field(default='', repr=False)
    mylight_timeout_seconds: int = Field(default=7200, gt=0)
    # SSH settings are validated on connection so a misconfigured tunnel only affects MyLight.
    mylight_ssh_enabled: bool = False
    mylight_ssh_host: str = ''
    mylight_ssh_port: int | str = 22
    mylight_ssh_user: str = ''
    mylight_ssh_password: str = Field(default='', repr=False)
    mylight_remote_host: str = '127.0.0.1'
    mylight_remote_port: int | str = 8800
    mylight_ssh_connect_timeout: int | str = 15
    mylight_auto_start: bool | str = Field(default=False, union_mode='left_to_right')
    mylight_remote_project_dir: str = ''
    mylight_remote_sumo_env: str = ''
    database_url: str = Field(default='', repr=False)

    skill_root: Path = BACKEND_ROOT / 'sumo_skills'
    workspace_root: Path = PROJECT_ROOT / 'workspace'
    output_root: Path = PROJECT_ROOT / 'outputs'
    upload_root: Path = PROJECT_ROOT / 'workspace' / 'uploads'
    local_input_roots: str = ''

    @property
    def input_directories(self) -> tuple[Path, ...]:
        """Explicitly shared import folders. Keep generated and uploaded files private."""
        roots = [Path(v.strip()).expanduser() for v in self.local_input_roots.split(';') if v.strip()]
        if any(not root.is_absolute() or root.parent == root for root in roots):
            raise ValueError('LOCAL_INPUT_ROOTS 需为绝对目录，不可开放整个磁盘。')
        return tuple(root.resolve() for root in roots) or ((self.workspace_root / 'inputs').resolve(),)

    sumo_home: str = ''
    netconvert_binary: str = 'netconvert'
    skill_timeout_seconds: int = Field(default=240, gt=0)
    http_timeout_seconds: int = Field(default=45, gt=0)
    max_concurrent_jobs: int = Field(default=1, ge=1, le=4)
    osm_user_agent: str = 'SUMO-Agent/0.1 local research'
    log_level: str = 'INFO'
    log_file_level: str = 'DEBUG'
    log_dir: Path = BACKEND_ROOT / 'log'
    log_rotation: str = '10 MB'
    log_retention: str = '7 days'
    background_timeout_seconds: float = Field(default=120, gt=0)
    real_network_timeout_seconds: float = Field(default=900, gt=0)
    traffic_cache_root: Path = PROJECT_ROOT / 'workspace' / 'cache' / 'traffic'
    traffic_probe_seconds: float = Field(default=900, gt=0)
    traffic_probe_limit: int = Field(default=7, ge=2, le=12)
    traffic_calibration_timeout_seconds: float = Field(default=90, gt=0)
    traffic_measure_timeout_seconds: float = Field(default=90, gt=0)
    traffic_max_vehicles: int = Field(default=100000, gt=0)

    @field_validator('skill_root', 'workspace_root', 'output_root', 'upload_root', 'log_dir', 'traffic_cache_root', mode='before')
    @classmethod
    def absolute_paths(cls, value):
        path = Path(value).expanduser()
        return (path if path.is_absolute() else BACKEND_ROOT / path).resolve()


settings = Settings()
