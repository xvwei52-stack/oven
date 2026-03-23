import os
from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.models import Base


# 1) 从项目根目录的 .env 读取配置（如果环境变量已设置则不覆盖）
def _load_env_file() -> None:
    repo_root = Path(__file__).resolve().parents[2]
    env_path = repo_root / ".env"
    if not env_path.exists():
        return

    for line in env_path.read_text(encoding="utf-8").splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        if "=" not in s:
            continue
        key, value = s.split("=", 1)
        key = key.strip()
        value = value.strip().strip("'").strip('"')
        if key and key not in os.environ:
            os.environ[key] = value


_load_env_file()

# 2) 数据库连接串：优先使用 .env / 环境变量中的 DATABASE_URL
DATABASE_URL = os.getenv("DATABASE_URL")
if not DATABASE_URL:
    # 默认回退到 sqlite（用于你当前本机还没配置 MySQL 时的开发）
    db_path = Path(__file__).resolve().parents[2] / "netbelt.db"
    DATABASE_URL = f"sqlite:///{db_path.as_posix()}"

is_sqlite = DATABASE_URL.startswith("sqlite://")
connect_args = {"check_same_thread": False} if is_sqlite else {}

engine = create_engine(
    DATABASE_URL,
    connect_args=connect_args,
    pool_pre_ping=True,
)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)


def init_db() -> None:
    # 自动建表：存在就跳过，不会破坏已有表
    if os.getenv("AUTO_CREATE_TABLES", "true").lower() not in {"1", "true", "yes", "y"}:
        return

    try:
        Base.metadata.create_all(bind=engine)
    except Exception as e:
        raise RuntimeError(
            "数据库初始化失败：请检查 MySQL 连接信息、网络可达性以及数据库权限。"
        ) from e


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
