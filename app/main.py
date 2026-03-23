import sys
from pathlib import Path
from fastapi import FastAPI
from contextlib import asynccontextmanager

# 兼容脚本方式启动: python app/main.py
# 将项目根目录加入模块搜索路径，确保 `from app...` 可解析
PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.core.database import init_db
from app.tasks.scheduler import start_scheduler, scheduler
from app.api import endpoints

@asynccontextmanager
async def lifespan(app: FastAPI):
    # 启动时执行
    print("系统初始化中...")
    init_db()
    # TODO: 这里可以加一段逻辑调用 /api/ServerTime 校准工控机本地时间
    start_scheduler()
    
    yield
    
    # 关闭时执行
    print("系统关闭中...")
    scheduler.shutdown()

app = FastAPI(lifespan=lifespan, title="网带氧化炉 MES 集成系统")

# 挂载我们第三步写的路由
app.include_router(endpoints.router)


if __name__ == "__main__":
    # 允许你直接：python app/main.py 也能启动服务并常驻
    import os
    import uvicorn

    port = int(os.getenv("PORT", "8000"))
    uvicorn.run(
        "app.main:app",
        host="0.0.0.0",
        port=port,
        reload=False,
        log_level="info",
    )