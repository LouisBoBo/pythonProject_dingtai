from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

# 固定指向项目根目录 .env，避免工作目录变化读不到配置
_ENV_FILE = Path(__file__).resolve().parent.parent / ".env"


class Settings(BaseSettings):
    """从环境变量 / .env 加载运行配置。"""

    model_config = SettingsConfigDict(
        env_file=str(_ENV_FILE),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_host: str = "0.0.0.0"
    app_port: int = 8000
    # 经 Nginx 子路径反代时设置，如 /dingtai-api；本地直连保持空
    root_path: str = ""

    dify_api_base: str = "https://api.dify.ai/v1"
    dify_api_key: str = ""
    dify_timeout_seconds: float = 90.0
    dify_ssl_verify: bool = True


def get_settings() -> Settings:
    # 不缓存：修改 .env 后无需依赖进程重启即可读到新密钥（配合 uvicorn --reload）
    return Settings()
