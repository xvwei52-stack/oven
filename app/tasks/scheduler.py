import asyncio
import json
import logging
import os
from datetime import datetime
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from sqlalchemy.orm import Session
from app.integrations.mqtt_clients import mqtt_service
from app.core.database import SessionLocal
from app.models import ProcessData, OfflineRetryQueue, WorkOrderRecord, DeviceConfigRecord
from app.integrations.mes_clients import MESClient
from app.integrations.plc_driver import PLCDriver

logger = logging.getLogger(__name__)

# 实例化全局客户端和驱动
mes_client = MESClient()
plc_driver = PLCDriver()
scheduler = AsyncIOScheduler()

# ==========================================
# 任务 1: 高频采集数据落库 (每 60~300s 执行)
# ==========================================
async def collect_plc_data_job():
    """从 PLC 读取实时参数，并存入本地数据库"""
    db: Session = SessionLocal()
    try:
        # 1. 找到当前正在“加工中”的工单 (ExpStatus == '0')
        active_order = db.query(WorkOrderRecord).filter(WorkOrderRecord.exp_status == "0").first()
        if not active_order:
            # 如果当前没有在加工的工单，也可以选择采集环境数据或直接跳过
            return

        # 2. 读取 PLC 真实数据
        plc_data = plc_driver.read_all_parameters()
        # 避免出现缺字段导致上传 MES 失败（NetBeltDetail 要求字段全量必填）
        required_keys = (
            [f"ActualTemp{i}" for i in range(1, 12)]
            + [f"ActualO{i}" for i in range(1, 6)]
            + [f"ActualLD{i}" for i in range(1, 6)]
            + ["Speed"]
        )
        if not plc_data or any(k not in plc_data for k in required_keys):
            logger.warning("PLC 数据不完整，跳过本次落库，等待下次采集。")
            return

        mqtt_service.publish_telemetry(plc_data)

        # 3. 组装并写入过程数据表
        new_data = ProcessData(
            exp_start_id=active_order.exp_start_id,
            sn=active_order.sn,
            process_no=active_order.process_no,
            # 11个温区
            temp_1=plc_data.get("ActualTemp1"), temp_2=plc_data.get("ActualTemp2"),
            temp_3=plc_data.get("ActualTemp3"), temp_4=plc_data.get("ActualTemp4"),
            temp_5=plc_data.get("ActualTemp5"), temp_6=plc_data.get("ActualTemp6"),
            temp_7=plc_data.get("ActualTemp7"), temp_8=plc_data.get("ActualTemp8"),
            temp_9=plc_data.get("ActualTemp9"), temp_10=plc_data.get("ActualTemp10"),
            temp_11=plc_data.get("ActualTemp11"),
            # 5个氧含量
            o2_1=plc_data.get("ActualO1"), o2_2=plc_data.get("ActualO2"),
            o2_3=plc_data.get("ActualO3"), o2_4=plc_data.get("ActualO4"),
            o2_5=plc_data.get("ActualO5"),
            # 5个露点
            ld_1=plc_data.get("ActualLD1"), ld_2=plc_data.get("ActualLD2"),
            ld_3=plc_data.get("ActualLD3"), ld_4=plc_data.get("ActualLD4"),
            ld_5=plc_data.get("ActualLD5"),
            speed=plc_data.get("Speed"),
            ts=datetime.now(),
            is_uploaded=False  # 标记为未上传
        )
        db.add(new_data)
        db.commit()
        logger.info(f"成功采集一组 PLC 数据，关联任务: {active_order.exp_start_id}")
    finally:
        db.close()

# ==========================================
# 任务 2: 定时批量上传过程数据 (每 1~5min 执行)
# ==========================================
async def upload_process_data_job():
    """查询未上传的数据，打包发给 MES"""
    db: Session = SessionLocal()
    try:
        # 1. 查询最多 50 条未上传的数据，防止单次包过大
        unuploaded_data = db.query(ProcessData).filter(ProcessData.is_uploaded == False).limit(50).all()
        if not unuploaded_data:
            return

        device_id = ""
        latest_cfg = (
            db.query(DeviceConfigRecord)
            .filter(DeviceConfigRecord.device_id != None)  # noqa: E711
            .order_by(DeviceConfigRecord.updated_at.desc())
            .first()
        )
        if latest_cfg:
            device_id = latest_cfg.device_id
        if not device_id:
            device_id = os.getenv("DEVICE_ID", "").strip()
        if not device_id:
            logger.error("缺少 device_id 配置，无法上传 NetBeltDetail。")
            return
            
        # 2. 转换为 MES 接口规范 NetBeltDetail 要求的格式
        payload_list = []
        included_records = []
        for d in unuploaded_data:
            # 兜底：历史数据可能存在空字段，跳过以避免发送 "None" 字符串
            required_fields = [
                d.temp_1,
                d.temp_2,
                d.temp_3,
                d.temp_4,
                d.temp_5,
                d.temp_6,
                d.temp_7,
                d.temp_8,
                d.temp_9,
                d.temp_10,
                d.temp_11,
                d.o2_1,
                d.o2_2,
                d.o2_3,
                d.o2_4,
                d.o2_5,
                d.ld_1,
                d.ld_2,
                d.ld_3,
                d.ld_4,
                d.ld_5,
                d.speed,
                d.ts,
            ]
            if any(v is None for v in required_fields):
                continue

            payload_list.append({
                "ExpStartId": d.exp_start_id,
                "DeviceId": device_id,
                "SN": d.sn,
                "ProcessNo": d.process_no,
                # 全部转换为字符串发包
                "ActualTemp1": str(d.temp_1),
                "ActualTemp2": str(d.temp_2),
                "ActualTemp3": str(d.temp_3),
                "ActualTemp4": str(d.temp_4),
                "ActualTemp5": str(d.temp_5),
                "ActualTemp6": str(d.temp_6),
                "ActualTemp7": str(d.temp_7),
                "ActualTemp8": str(d.temp_8),
                "ActualTemp9": str(d.temp_9),
                "ActualTemp10": str(d.temp_10),
                "ActualTemp11": str(d.temp_11),
                "ActualO1": str(d.o2_1),
                "ActualO2": str(d.o2_2),
                "ActualO3": str(d.o2_3),
                "ActualO4": str(d.o2_4),
                "ActualO5": str(d.o2_5),
                "ActualLD1": str(d.ld_1),
                "ActualLD2": str(d.ld_2),
                "ActualLD3": str(d.ld_3),
                "ActualLD4": str(d.ld_4),
                "ActualLD5": str(d.ld_5),
                "Speed": str(d.speed),
                "Ts": d.ts.strftime("%Y-%m-%d %H:%M:%S"),
            })
            included_records.append(d)

        # 3. 发送给 MES (接口名: NetBeltDetail)
        is_success, _ = await mes_client.upload_process_data(db, payload_list)
        
        # 4. 如果上传成功，标记本地数据已上传
        if is_success:
            for d in included_records:
                d.is_uploaded = True
            db.commit()
            logger.info(f"成功批量上传 {len(included_records)} 条过程数据")
    finally:
        db.close()

# ==========================================
# 任务 3: 断网重传队列消费 (每 1 min 执行)
# ==========================================
async def process_offline_queue_job():
    """断网恢复后的兜底机制：重发失败的 API 请求"""
    db: Session = SessionLocal()
    try:
        # 1. 查找所有未成功的离线任务，按时间先后顺序处理
        offline_tasks = db.query(OfflineRetryQueue).filter(OfflineRetryQueue.is_success == False).order_by(OfflineRetryQueue.created_at.asc()).all()
        if not offline_tasks:
            return

        for task in offline_tasks:
            task.retry_count += 1
            payload_data = json.loads(task.payload)
            api_name = task.api_name

            # 2. 重新调用发送逻辑（不入队，避免无限堆积）
            if api_name == "ExpFile":
                local_path = payload_data.get("local_path")
                # form-data 所需字段在 payload_data 里；local_path 不属于 form 字段
                form_payload = {k: v for k, v in payload_data.items() if k != "local_path"}
                if local_path:
                    ok = await mes_client.upload_exp_file_once(form_payload, local_path)
                else:
                    ok = False
                if ok:
                    task.is_success = True
                    logger.info("离线文件重传成功")
            else:
                # 统一走 JSON envelope 重发（ExpStart/NetBeltDetail/ExpEnd/DeviceStatus...）
                is_success, _ = await mes_client.post_payload(payload_data)
                if is_success:
                    task.is_success = True
                    logger.info(f"离线任务重传成功: {api_name}")
            
        db.commit()
    finally:
        db.close()

# ==========================================
# 注册并启动调度器
# ==========================================
def start_scheduler():
    # 文档要求：采集频率 60~300s，上传频率 1~5min
    collect_seconds = int(os.getenv("COLLECT_INTERVAL_SECONDS", "60"))
    upload_seconds = int(os.getenv("UPLOAD_INTERVAL_SECONDS", "60"))

    scheduler.add_job(collect_plc_data_job, 'interval', seconds=collect_seconds, id='collect_plc', replace_existing=True)
    scheduler.add_job(upload_process_data_job, 'interval', seconds=upload_seconds, id='upload_data', replace_existing=True)
    scheduler.add_job(process_offline_queue_job, 'interval', minutes=1, id='retry_offline', replace_existing=True)
    
    scheduler.start()
    logger.info("后台任务调度器已启动...")