import os
import uuid
import json
from pathlib import Path
from datetime import datetime
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.models import WorkOrderRecord, OfflineRetryQueue, ProcessData, ReportFileRecord
from app.models import ProcessParameterRecord, WorkOrderSessionRecord, DeviceConfigRecord
from app.schemas import (
    ExpStartData,
    StandardResponse,
    DeviceStatusData,
    ProcessParameterUpsertRequest,
    WorkIdOnlyConfirmStartRequest,
    WorkIdProgramRequest,
    WorkIdEndRequest,
    DeviceConfigUpsertRequest,
    ManualUploadProcessDataRequest,
)
from app.integrations.mes_clients import MESClient
from app.services.report_generator import build_bg_excel, build_qx_curves, points_from_orm_rows
from app.services.process_parameter_service import validate_parameters, build_pramater_actual

router = APIRouter()
mes_client = MESClient()
DEVICE_ID = os.getenv("DEVICE_ID", "").strip()


def get_latest_device_config(db: Session) -> DeviceConfigRecord | None:
    return (
        db.query(DeviceConfigRecord)
        .filter(DeviceConfigRecord.device_id != None)  # noqa: E711
        .order_by(DeviceConfigRecord.updated_at.desc())
        .first()
    )


def get_latest_device_id(db: Session) -> str:
    cfg = get_latest_device_config(db)
    return cfg.device_id if cfg else DEVICE_ID

REPORT_DIR = Path(__file__).resolve().parents[2] / os.getenv("REPORT_DIR", "reports")


# ==========================================
# 开工准备：WorkID -> 查询工单/当前工序/数量
# ==========================================

# ==========================================
# 设备配置：读/写
# ==========================================
@router.get("/device/config")
async def get_device_config(db: Session = Depends(get_db)):
    cfg = get_latest_device_config(db)
    if not cfg:
        return {
            "status": "not_found",
            "device_id": None,
            "post_data_domain": None,
            "dev_status_url": None,
        }
    return {
        "status": "success",
        "device_id": cfg.device_id,
        "post_data_domain": cfg.post_data_domain,
        "dev_status_url": cfg.dev_status_url,
        "ip": cfg.ip,
    }


@router.post("/device/config")
async def upsert_device_config(
    req: DeviceConfigUpsertRequest,
    db: Session = Depends(get_db),
):
    # 设备工作中禁止编辑
    active_session = (
        db.query(WorkOrderSessionRecord)
        .filter(WorkOrderSessionRecord.ended_at.is_(None))
        .first()
    )
    if active_session:
        raise HTTPException(status_code=409, detail="设备工作中：禁止编辑设备配置")

    device_id = req.device_id.strip()
    if not device_id.isdigit() or len(device_id) != 18:
        raise HTTPException(status_code=400, detail="device_id 必须为 18 位数字")
    if not req.post_data_domain.strip() or not req.dev_status_url.strip():
        raise HTTPException(status_code=400, detail="post_data_domain 与 dev_status_url 均为必填")

    latest = get_latest_device_config(db)
    old_device_id = req.old_device_id
    if not old_device_id and latest and latest.device_id != device_id:
        old_device_id = latest.device_id

    # 1) 先写入本地表
    cfg = latest
    if cfg:
        cfg.device_id = device_id
        cfg.post_data_domain = req.post_data_domain.strip()
        cfg.dev_status_url = req.dev_status_url.strip()
        cfg.ip = os.getenv("PLC_IP")
        cfg.updated_at = datetime.now()
        db.commit()
    else:
        cfg = DeviceConfigRecord(
            device_id=device_id,
            post_data_domain=req.post_data_domain.strip(),
            dev_status_url=req.dev_status_url.strip(),
            ip=os.getenv("PLC_IP"),
        )
        db.add(cfg)
        db.commit()

    # 2) 上传至数据采集系统（AddDevice）
    ok = await mes_client.add_device(
        db,
        device_id=device_id,
        post_data_domain=req.post_data_domain.strip(),
        dev_status_url=req.dev_status_url.strip(),
        old_device_id=old_device_id,
        ip=os.getenv("PLC_IP"),
    )
    if not ok:
        raise HTTPException(status_code=502, detail="已写入本地配置，但上传数据采集系统失败")

    return {"status": "success", "device_id": device_id}

@router.post("/work-orders/prepare/{work_id}")
async def prepare_work_order(work_id: str, db: Session = Depends(get_db)):
    ok, data = await mes_client.get_items_of_batch_tech(work_id)
    if not ok or not isinstance(data, dict):
        raise HTTPException(status_code=400, detail=f"MES 查询失败: {data}")

    exp_items = data.get("ExpItems") or []
    if not isinstance(exp_items, list) or not exp_items:
        raise HTTPException(status_code=400, detail="MES 返回未包含 ExpItems")

    # 默认“当前工序”：按 SequenceNo 升序取第一个
    exp_items_sorted = sorted(
        exp_items,
        key=lambda x: int(x.get("SequenceNo", 0)) if str(x.get("SequenceNo", "")).isdigit() else 0,
    )
    first = exp_items_sorted[0]
    suggested_process_no = str(first.get("ProcessNo", ""))
    suggested_item_name = str(first.get("ItemName", ""))
    suggested_qty = int(first.get("StartAmount", 0) or 0)

    # 取程序：根据 ProcessNo 在程序名中做匹配（如果匹配不到则返回第一个程序）
    program_name = None
    device_id = get_latest_device_id(db)
    if device_id and data.get("ProdNum"):
        ok_prog, prog_list = await mes_client.list_exp_programs(device_id, str(data.get("ProdNum")))
        if ok_prog and isinstance(prog_list, list) and prog_list:
            pn = str(suggested_process_no)
            candidates = [p for p in prog_list if pn and pn in str(p.get("ProgramName", ""))]
            program_name = str(candidates[0].get("ProgramName")) if candidates else str(prog_list[0].get("ProgramName"))

    return {
        "status": "success",
        "work_id": work_id,
        "order": {
            "SN": data.get("SN"),
            "ProductNum": data.get("ProdNum"),
            "ProductName": data.get("ProductName"),
            "DrawingNo": data.get("DrawingNo"),
            "Batch": data.get("Batch"),
        },
        "exp_items": exp_items_sorted,
        "suggested_current": {
            "ProcessNo": suggested_process_no,
            "ItemName": suggested_item_name,
            "Qty": suggested_qty,
            "ExpQty": suggested_qty,
        },
        "suggested_program": {
            "ProgramName": program_name,
        },
    }


# ==========================================
# 开工确认：前端只需 WorkID + 开工人员 + 可选工序/数量修改
# 后端负责生成 PramaterActual 并完成 ExpStart 上报
# ==========================================
@router.post("/work-orders/start-by-workid/{work_id}")
async def start_work_order_by_workid(
    work_id: str,
    req: WorkIdOnlyConfirmStartRequest,
    db: Session = Depends(get_db),
):
    # 1) 查询工单/工序
    ok, data = await mes_client.get_items_of_batch_tech(work_id)
    if not ok or not isinstance(data, dict):
        raise HTTPException(status_code=400, detail=f"MES 查询失败: {data}")

    exp_items = data.get("ExpItems") or []
    if not isinstance(exp_items, list) or not exp_items:
        raise HTTPException(status_code=400, detail="MES 返回未包含 ExpItems")

    # 默认选择建议工序：按 SequenceNo 升序取第一个
    exp_items_sorted = sorted(
        exp_items,
        key=lambda x: int(x.get("SequenceNo", 0)) if str(x.get("SequenceNo", "")).isdigit() else 0,
    )
    default_item = exp_items_sorted[0]
    selected_process_no = req.ProcessNo or str(default_item.get("ProcessNo", ""))
    selected_item = None
    for it in exp_items_sorted:
        if str(it.get("ProcessNo", "")) == str(selected_process_no):
            selected_item = it
            break
    if selected_item is None:
        selected_item = default_item

    selected_item_name = str(selected_item.get("ItemName", ""))
    start_amount = int(selected_item.get("StartAmount", 0) or 0)
    qty = start_amount
    exp_qty = int(req.ExpQty) if req.ExpQty is not None else start_amount

    # 2) 取工艺参数 PramaterActual（后端生成/存储）
    param_rec = (
        db.query(ProcessParameterRecord)
        .filter(ProcessParameterRecord.work_id == work_id, ProcessParameterRecord.is_deleted == False)  # noqa: E712
        .order_by(ProcessParameterRecord.updated_at.desc())
        .first()
    )
    if param_rec is None or not param_rec.pramater_actual:
        raise HTTPException(status_code=400, detail="缺少工艺参数：请先调用 /process-parameters/{work_id} 存参数")

    pramater_actual = param_rec.pramater_actual

    device_id = get_latest_device_id(db)

    # 取程序名：根据 selected_process_no 在程序名中匹配
    program_name = ""
    if device_id and data.get("ProdNum"):
        ok_prog, prog_list = await mes_client.list_exp_programs(device_id, str(data.get("ProdNum")))
        if ok_prog and isinstance(prog_list, list) and prog_list:
            pn = str(selected_process_no)
            candidates = [p for p in prog_list if pn and pn in str(p.get("ProgramName", ""))]
            if candidates:
                program_name = str(candidates[0].get("ProgramName") or "")
            else:
                program_name = str(prog_list[0].get("ProgramName") or "")

    payload = {
        "Id": "",
        "DeviceId": device_id,
        "SN": data.get("SN"),
        "ProductNum": data.get("ProdNum"),
        "ProductName": data.get("ProductName"),
        "DrawingNo": data.get("DrawingNo"),
        "Batch": data.get("Batch"),
        "Qty": qty,
        "ProcessNo": str(selected_process_no),
        "ItemName": selected_item_name,
        "ExpQty": exp_qty,
        "StartTs": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "StartExperID": req.StartExperID,
        "ExpStatus": "0",
        "ProgramName": program_name,
        "PramaterActual": pramater_actual,
    }

    # 3) 上报 ExpStart（断网则入离线队列，生成本地 exp_start_id）
    is_success, response_data = await mes_client.report_exp_start(db, payload)
    if is_success and isinstance(response_data, dict) and "Id" in response_data:
        exp_start_id = response_data["Id"]
        is_start_uploaded = True
    else:
        exp_start_id = uuid.uuid4().hex
        is_start_uploaded = False

        # 回填离线队列中 Data.Id，便于网络恢复重试后关联
        queued_task = (
            db.query(OfflineRetryQueue)
            .filter(
                OfflineRetryQueue.is_success == False,  # noqa: E712
                OfflineRetryQueue.api_code == "common_002",
                OfflineRetryQueue.api_name == "ExpStart",
            )
            .order_by(OfflineRetryQueue.created_at.desc())
            .first()
        )
        if queued_task:
            try:
                queued_payload = json.loads(queued_task.payload)
                queued_data = queued_payload.get("Data", {})
                if isinstance(queued_data, dict):
                    queued_data["Id"] = exp_start_id
                    queued_payload["Data"] = queued_data
                    queued_task.payload = json.dumps(queued_payload, ensure_ascii=False)
                    db.commit()
            except Exception:
                pass

    # 4) 落库工单运行记录
    new_record = WorkOrderRecord(
        exp_start_id=exp_start_id,
        sn=payload["SN"],
        product_num=payload["ProductNum"],
        product_name=payload["ProductName"],
        drawing_no=payload["DrawingNo"],
        batch=payload["Batch"],
        process_no=payload["ProcessNo"],
        item_name=payload["ItemName"],
        qty=qty,
        exp_qty=exp_qty,
        exp_status="0",
        start_ts=datetime.now(),
        start_exper_id=req.StartExperID,
        parameter_actual=pramater_actual,
        is_start_uploaded=is_start_uploaded,
    )
    db.add(new_record)
    db.commit()

    # 记录本次 WorkID 对应的 exp_start_id，供结束时再次扫描 WorkID 查回
    session_rec = WorkOrderSessionRecord(work_id=work_id, exp_start_id=exp_start_id)
    db.add(session_rec)
    db.commit()

    # 程序执行开始（DeviceStatusV2：DevStatus=6）
    if device_id:
        device_status_payload = {
            "DeviceId": device_id,
            "DevStatus": "6",
            "Ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "Remark": "程序执行开始",
        }
        # 忽略返回值：断网会入队
        await mes_client.report_device_status(db, device_status_payload)

    return {
        "status": "success",
        "msg": "开工成功",
        "exp_start_id": exp_start_id,
        "is_offline": not is_start_uploaded,
        "ProcessNo": payload["ProcessNo"],
        "ExpQty": exp_qty,
        "ProgramName": program_name,
    }


# ==========================================
# 结束工单（WorkID 版）：便于再次扫描同一张流转卡
# ==========================================
@router.post("/work-orders/end-by-workid/{work_id}")
async def end_work_order_by_workid(
    work_id: str,
    req: WorkIdEndRequest,
    db: Session = Depends(get_db),
):
    # 找到最近一次未结束的会话
    session_rec = (
        db.query(WorkOrderSessionRecord)
        .filter(WorkOrderSessionRecord.work_id == work_id)
        .filter(WorkOrderSessionRecord.ended_at.is_(None))
        .order_by(WorkOrderSessionRecord.created_at.desc())
        .first()
    )
    if not session_rec:
        raise HTTPException(status_code=404, detail="未找到该 WorkID 对应的开工会话")

    # end_work_order 使用 exp_start_id 作为关键字
    exp_start_id = session_rec.exp_start_id
    await end_work_order(exp_start_id, req.end_exper_id, db)

    session_rec.ended_at = datetime.now()
    db.commit()

    return {"status": "success", "msg": "完工打卡完成", "exp_start_id": exp_start_id}


# ==========================================
# 获取程序内容给前端本地调用
# 前端：拿到 ProgramContent 后写入本地/触发执行
# ==========================================
@router.post("/work-orders/program/{work_id}")
async def get_program_content(work_id: str, req: WorkIdProgramRequest, db: Session = Depends(get_db)):
    ok, data = await mes_client.get_items_of_batch_tech(work_id)
    if not ok or not isinstance(data, dict):
        raise HTTPException(status_code=400, detail=f"MES 查询失败: {data}")

    exp_items = data.get("ExpItems") or []
    if not isinstance(exp_items, list) or not exp_items:
        raise HTTPException(status_code=400, detail="MES 返回未包含 ExpItems")

    exp_items_sorted = sorted(
        exp_items,
        key=lambda x: int(x.get("SequenceNo", 0)) if str(x.get("SequenceNo", "")).isdigit() else 0,
    )
    chosen = exp_items_sorted[0]
    if req.ProcessNo:
        for it in exp_items_sorted:
            if str(it.get("ProcessNo", "")) == str(req.ProcessNo):
                chosen = it
                break

    selected_process_no = str(chosen.get("ProcessNo", ""))
    selected_process_name = str(chosen.get("ItemName", ""))
    product_num = data.get("ProdNum")

    device_id = get_latest_device_id(db)
    if not device_id or not product_num:
        raise HTTPException(status_code=400, detail="缺少 DEVICE_ID 或 ProductNum")

    ok_prog, prog_list = await mes_client.list_exp_programs(device_id, str(product_num))
    if not ok_prog or not isinstance(prog_list, list) or not prog_list:
        raise HTTPException(status_code=400, detail=f"获取程序列表失败: {prog_list}")

    pn = selected_process_no
    candidates = [p for p in prog_list if pn and pn in str(p.get("ProgramName", ""))]
    program_name = str(candidates[0].get("ProgramName")) if candidates else str(prog_list[0].get("ProgramName"))

    ok_prog_detail, detail = await mes_client.get_exp_program(
        device_id,
        str(product_num),
        program_name=program_name,
    )
    if not ok_prog_detail or not isinstance(detail, dict):
        raise HTTPException(status_code=400, detail=f"下载程序失败: {detail}")

    if not req.include_content:
        detail = {k: detail.get(k) for k in ["Id", "ProgramName", "ProgramType", "ProductNum", "DeviceId"]}

    return {
        "status": "success",
        "work_id": work_id,
        "selected": {
            "ProcessNo": selected_process_no,
            "ItemName": selected_process_name,
        },
        "program": detail,
        "ProgramName": program_name,
    }


# ==========================================
# 工艺参数（生成 PramaterActual JSON 字符串）
# 前端按 WorkID 管理：增删改查
# ==========================================
@router.post("/process-parameters/{work_id}")
async def upsert_process_parameters(
    work_id: str,
    req: ProcessParameterUpsertRequest,
    db: Session = Depends(get_db),
):
    params = validate_parameters(req.parameters)
    require_all = os.getenv("PARAMETER_REQUIRE_ALL", "true").lower() in {"1", "true", "yes", "y"}
    pramater_actual = build_pramater_actual(params, require_all=require_all)

    rec = (
        db.query(ProcessParameterRecord)
        .filter(
            ProcessParameterRecord.work_id == work_id,
            ProcessParameterRecord.is_deleted == False,  # noqa: E712
        )
        .order_by(ProcessParameterRecord.updated_at.desc())
        .first()
    )

    if rec is None:
        rec = ProcessParameterRecord(
            work_id=work_id,
            device_id=get_latest_device_id(db),
            pramater_actual=pramater_actual,
            parameters_raw=json.dumps(req.parameters, ensure_ascii=False),
            is_deleted=False,
        )
        db.add(rec)
    else:
        rec.device_id = get_latest_device_id(db)
        rec.pramater_actual = pramater_actual
        rec.parameters_raw = json.dumps(req.parameters, ensure_ascii=False)

    # 更新 updated_at
    rec.updated_at = datetime.now()
    db.commit()

    return {"status": "success", "work_id": work_id, "pramater_actual": pramater_actual}


@router.get("/process-parameters/{work_id}")
async def get_process_parameters(work_id: str, db: Session = Depends(get_db)):
    rec = (
        db.query(ProcessParameterRecord)
        .filter(
            ProcessParameterRecord.work_id == work_id,
            ProcessParameterRecord.is_deleted == False,  # noqa: E712
        )
        .order_by(ProcessParameterRecord.updated_at.desc())
        .first()
    )
    if rec is None:
        return {"status": "not_found", "work_id": work_id, "pramater_actual": None}
    return {
        "status": "success",
        "work_id": work_id,
        "device_id": rec.device_id,
        "pramater_actual": rec.pramater_actual,
        "parameters_raw": rec.parameters_raw,
    }


@router.delete("/process-parameters/{work_id}")
async def delete_process_parameters(work_id: str, db: Session = Depends(get_db)):
    rec = (
        db.query(ProcessParameterRecord)
        .filter(
            ProcessParameterRecord.work_id == work_id,
            ProcessParameterRecord.is_deleted == False,  # noqa: E712
        )
        .order_by(ProcessParameterRecord.updated_at.desc())
        .first()
    )
    if rec is None:
        return {"status": "not_found", "work_id": work_id}

    rec.is_deleted = True
    rec.updated_at = datetime.now()
    db.commit()
    return {"status": "success", "work_id": work_id}

# ==========================================
# 1. 供本地前端调用的接口 (扫码后点击开工)
# ==========================================
@router.post("/work-orders/start")
async def start_work_order(data: ExpStartData, db: Session = Depends(get_db)):
    """
    接收前端开工请求，分配任务ID并落库
    """
    # 1. 强制清空传入的 Id，联网请求时必须为空 
    payload = data.model_dump()
    payload["Id"] = "" 
    payload["StartTs"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    device_id = get_latest_device_id(db)
    if device_id:
        payload["DeviceId"] = device_id

    # 2. 调用 MES Client 进行开工上报
    is_success, response_data = await mes_client.report_exp_start(db, payload)

    # 3. 核心：处理断网降级 (分配 ExpStartId)
    # 如果联网成功，MES会返回生成的Id [cite: 512, 518]；如果断网，我们自己生成32位GUID 
    if is_success and isinstance(response_data, dict) and "Id" in response_data:
        exp_start_id = response_data["Id"]
        is_start_uploaded = True
    else:
        exp_start_id = uuid.uuid4().hex  # 生成 32 位本地 GUID
        is_start_uploaded = False

        # 断网降级：离线队列里已入队，但 Data.Id 仍是 ""，需要回填我们生成的 exp_start_id，
        # 否则网络恢复重试时 MES 无法把该任务与后续采集/上传的 ExpStartId 对上。
        queued_task = (
            db.query(OfflineRetryQueue)
            .filter(
                OfflineRetryQueue.is_success == False,  # noqa: E712
                OfflineRetryQueue.api_code == "common_002",
                OfflineRetryQueue.api_name == "ExpStart",
            )
            .order_by(OfflineRetryQueue.created_at.desc())
            .first()
        )
        if queued_task:
            try:
                queued_payload = json.loads(queued_task.payload)
                queued_data = queued_payload.get("Data", {})
                if isinstance(queued_data, dict):
                    queued_data["Id"] = exp_start_id
                    queued_payload["Data"] = queued_data
                    queued_task.payload = json.dumps(queued_payload, ensure_ascii=False)
                    db.commit()
            except Exception:
                # 队列回填失败不影响本地业务继续执行，但会影响网络恢复后的重发关联性
                pass

    # 4. 本地数据库落库：创建工单运行记录
    new_record = WorkOrderRecord(
        exp_start_id=exp_start_id,
        sn=data.SN,
        product_num=data.ProductNum,
        product_name=data.ProductName,
        drawing_no=data.DrawingNo,
        batch=data.Batch,
        process_no=data.ProcessNo,
        item_name=data.ItemName,
        qty=data.Qty,
        exp_qty=data.ExpQty,
        exp_status="0", # 0: 加工开始 
        start_ts=datetime.now(),
        start_exper_id=data.StartExperID,
        parameter_actual=data.PramaterActual,
        is_start_uploaded=is_start_uploaded
    )
    db.add(new_record)
    db.commit()

    return {
        "status": "success", 
        "msg": "开工成功", 
        "exp_start_id": exp_start_id, 
        "is_offline": not is_start_uploaded
    }

# ==========================================
# 2. 供本地前端调用的接口 (点击结束工单)
# ==========================================
@router.post("/work-orders/end/{exp_start_id}")
async def end_work_order(exp_start_id: str, end_exper_id: str, db: Session = Depends(get_db)):
    """
    完工结算，并触发上报
    """
    # 1. 查出本地工单记录
    record = db.query(WorkOrderRecord).filter(WorkOrderRecord.exp_start_id == exp_start_id).first()
    if not record:
        raise HTTPException(status_code=404, detail="工单记录不存在")

    device_id = get_latest_device_id(db)

    record.end_ts = datetime.now()
    record.exp_status = "1"  # 1: 加工完成 
    record.end_exper_id = end_exper_id

    # 2. 组装完工上报数据
    end_payload = {
        "ExpStartId": record.exp_start_id,
        "DeviceId": device_id,
        "SN": record.sn,
        "ProcessNo": record.process_no,
        "EndTs": record.end_ts.strftime("%Y-%m-%d %H:%M:%S"),
        "EndExperID": end_exper_id,
        "ExpStatus": "1",
        "ExpQty": record.exp_qty
    }

    # 3. 呼叫 MESClient 完工打卡
    is_success, _ = await mes_client.report_exp_end(db, end_payload)
    record.is_end_uploaded = is_success

    # 4. 补传该工单未上传的过程数据（避免定时任务还没来得及传完）
    # NetBeltDetail 按文档字段全量必填
    unuploaded_data = (
        db.query(ProcessData)
        .filter(ProcessData.exp_start_id == record.exp_start_id, ProcessData.is_uploaded == False)  # noqa: E712
        .order_by(ProcessData.ts.asc())
        .limit(500)
        .all()
    )

    if device_id and unuploaded_data:
        payload_list = []
        included_records = []
        for d in unuploaded_data:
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

            payload_list.append(
                {
                    "ExpStartId": d.exp_start_id,
                    "DeviceId": device_id,
                    "SN": d.sn,
                    "ProcessNo": d.process_no,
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
                }
            )
            included_records.append(d)

        if payload_list:
            ok, _ = await mes_client.upload_process_data(db, payload_list)
            if ok:
                for d in included_records:
                    d.is_uploaded = True
                db.commit()

    # 程序执行结束（DeviceStatusV2：DevStatus=7）
    if device_id:
        device_status_payload = {
            "DeviceId": device_id,
            "DevStatus": "7",
            "Ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "Remark": "程序执行结束",
        }
        await mes_client.report_device_status(db, device_status_payload)

    # 5. 生成 BG/QX 报告文件并上传（失败则进入离线重试）
    # 从本地该工单过程数据生成报表点
    process_rows = (
        db.query(ProcessData)
        .filter(ProcessData.exp_start_id == record.exp_start_id)
        .order_by(ProcessData.ts.asc())
        .limit(100000)
        .all()
    )
    points = points_from_orm_rows(process_rows) if process_rows else []

    # 如果已有成功上传的文件，则直接跳过
    bg_rec = (
        db.query(ReportFileRecord)
        .filter(ReportFileRecord.exp_start_id == record.exp_start_id, ReportFileRecord.file_type_code == "BG")
        .first()
    )
    qx_rec = (
        db.query(ReportFileRecord)
        .filter(ReportFileRecord.exp_start_id == record.exp_start_id, ReportFileRecord.file_type_code == "QX")
        .first()
    )

    # 分配三位流水：第一次默认 BG=001, QX=002；若已存在则继续使用已有 seq
    if bg_rec is None:
        bg_seq = 1
        bg_rec = ReportFileRecord(
            exp_start_id=record.exp_start_id,
            file_type_code="BG",
            seq=bg_seq,
            local_path="",
            is_uploaded=False,
        )
        db.add(bg_rec)
    if qx_rec is None:
        qx_seq = bg_rec.seq + 1
        qx_rec = ReportFileRecord(
            exp_start_id=record.exp_start_id,
            file_type_code="QX",
            seq=qx_seq,
            local_path="",
            is_uploaded=False,
        )
        db.add(qx_rec)

    # 生成并上传 BG/QX
    uploaded_bg = bg_rec.is_uploaded
    uploaded_qx = qx_rec.is_uploaded

    if not uploaded_bg and points:
        bg_path = build_bg_excel(
            output_dir=REPORT_DIR,
            device_id=device_id,
            sn=record.sn,
            process_no=record.process_no,
            seq=bg_rec.seq,
            points=points,
            parameter_actual_json=record.parameter_actual,
        )
        bg_rec.local_path = bg_path.as_posix()
        ok_bg = await mes_client.upload_exp_file(
            db,
            exp_start_id=record.exp_start_id,
            device_id=device_id,
            sn=record.sn,
            process_no=record.process_no,
            file_type=2,  # 文档：FileType 2=报告文件
            local_path=bg_rec.local_path,
        )
        if ok_bg:
            bg_rec.is_uploaded = True

    if not uploaded_qx and points:
        qx_path = build_qx_curves(
            output_dir=REPORT_DIR,
            device_id=device_id,
            sn=record.sn,
            process_no=record.process_no,
            seq=qx_rec.seq,
            points=points,
        )
        qx_rec.local_path = qx_path.as_posix()
        ok_qx = await mes_client.upload_exp_file(
            db,
            exp_start_id=record.exp_start_id,
            device_id=device_id,
            sn=record.sn,
            process_no=record.process_no,
            file_type=2,  # 文档：FileType 2=报告文件
            local_path=qx_rec.local_path,
        )
        if ok_qx:
            qx_rec.is_uploaded = True

    record.is_file_uploaded = bool(bg_rec.is_uploaded and qx_rec.is_uploaded)
    db.commit()

    return {
        "status": "success",
        "msg": "完工打卡、过程数据补传和报告文件上传流程已触发",
        "is_offline": (not is_success) or (not record.is_file_uploaded),
    }

# ==========================================
# 3. 供厂部 MES 平台调用的被动接口 (状态查岗)
# ==========================================
@router.get("/api/DeviceStatus", response_model=StandardResponse)
async def get_device_status(db: Session = Depends(get_db)):
    """
    实时查询设备状态接口 (接口文档要求的外露接口) [cite: 808]
    """
    try:
        # TODO: 从 PLC 驱动类 (PLCDriver) 获取真实状态，或从本地数据库获取最后状态
        current_status = "1" # 假设 1 代表开机 [cite: 825]
        device_id = get_latest_device_id(db)
        
        data = DeviceStatusData(
            DeviceId=device_id,
            DeviceStatus=current_status,
            TS=datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        )
        # 严格按照规范返回 Status="s" [cite: 823]
        return StandardResponse(Status="S", Msg="成功", Data=data) 
    except Exception as e:
        return StandardResponse(Status="E", Msg=str(e), Data=None)


# ==========================================
# 手动上传：上传未上传的过程数据（NetBeltDetail）
# ==========================================
@router.post("/work-orders/manual-upload-process-data/{exp_start_id}")
async def manual_upload_process_data(
    exp_start_id: str,
    req: ManualUploadProcessDataRequest,
    db: Session = Depends(get_db),
):
    device_id = get_latest_device_id(db)
    if not device_id:
        raise HTTPException(status_code=400, detail="缺少设备配置：device_id")

    batch_size = int(req.batch_size or 50)

    unuploaded_q = (
        db.query(ProcessData)
        .filter(ProcessData.exp_start_id == exp_start_id, ProcessData.is_uploaded == False)  # noqa: E712
        .order_by(ProcessData.ts.asc())
    )
    total_remaining = unuploaded_q.count()
    if total_remaining == 0:
        return {"status": "success", "exp_start_id": exp_start_id, "uploaded": 0, "remaining": 0}

    uploaded = 0
    while True:
        batch = (
            unuploaded_q.limit(batch_size).all()
        )
        if not batch:
            break

        payload_list = []
        included_records = []
        for d in batch:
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

            payload_list.append(
                {
                    "ExpStartId": d.exp_start_id,
                    "DeviceId": device_id,
                    "SN": d.sn,
                    "ProcessNo": d.process_no,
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
                }
            )
            included_records.append(d)

        if not payload_list:
            # 本批全都缺字段（极少见），避免死循环
            break

        full_payload = {
            "ApiCode": "NetBelt_001",
            "ApiName": "NetBeltDetail",
            "Data": payload_list,
        }
        ok, _ = await mes_client.post_payload(full_payload)
        if ok:
            for d in included_records:
                d.is_uploaded = True
            db.commit()
            uploaded += len(included_records)
        else:
            # 本次失败不写队列，保留 is_uploaded=false，供下一次手动重试
            return {
                "status": "failed",
                "exp_start_id": exp_start_id,
                "uploaded": uploaded,
                "remaining": max(0, total_remaining - uploaded),
            }

    return {
        "status": "success",
        "exp_start_id": exp_start_id,
        "uploaded": uploaded,
        "remaining": db.query(ProcessData).filter(ProcessData.exp_start_id == exp_start_id, ProcessData.is_uploaded == False).count(),  # noqa: E712
    }


# ==========================================
# 手动上传（按 WorkID）
# ==========================================
@router.post("/work-orders/manual-upload-process-data-by-workid/{work_id}")
async def manual_upload_process_data_by_workid(
    work_id: str,
    req: ManualUploadProcessDataRequest,
    db: Session = Depends(get_db),
):
    # 取最近一次会话：优先未结束；没有未结束则取最新结束
    session_rec = (
        db.query(WorkOrderSessionRecord)
        .filter(WorkOrderSessionRecord.work_id == work_id)
        .filter(WorkOrderSessionRecord.ended_at.is_(None))
        .order_by(WorkOrderSessionRecord.created_at.desc())
        .first()
    )
    if not session_rec:
        session_rec = (
            db.query(WorkOrderSessionRecord)
            .filter(WorkOrderSessionRecord.work_id == work_id)
            .filter(WorkOrderSessionRecord.ended_at.isnot(None))  # noqa: E711
            .order_by(WorkOrderSessionRecord.created_at.desc())
            .first()
        )
    if not session_rec:
        raise HTTPException(status_code=404, detail="未找到该 work_id 的开工会话")

    return await manual_upload_process_data(
        session_rec.exp_start_id,
        req,
        db,
    )