import httpx
import json
import os
from sqlalchemy.orm import Session
from app.models import OfflineRetryQueue
import logging
from pathlib import Path

logger = logging.getLogger(__name__)

class MESClient:
    def __init__(self, base_url: str | None = None):
        # 优先使用环境变量（你的 .env 里通常是外网地址 MES_BASE_URL_OUT）
        default_base = (
            os.getenv("MES_BASE_URL")
            or os.getenv("MES_BASE_URL_OUT")
            or "http://192.168.101.65:8098"
        )
        self.base_url = base_url or default_base
        self.post_url = f"{self.base_url}/api/PostData" # 大部分上报数据的统一入口 [cite: 612]

    @staticmethod
    def _is_success_status(result: dict) -> bool:
        status = result.get("Status")
        return isinstance(status, str) and status.lower() == "s"

    async def post_payload(self, payload: dict) -> tuple[bool, object]:
        """
        仅发送一次，不做断网兜底入队列。
        主要用于离线队列重试消费，避免再次写入离线队列导致无限堆积。
        """
        try:
            async with httpx.AsyncClient() as client:
                response = await client.post(self.post_url, json=payload, timeout=5.0)
                response.raise_for_status()
                result = response.json()
        except (httpx.RequestError, httpx.TimeoutException) as e:
            return False, str(e)

        if self._is_success_status(result):
            return True, result.get("Data")

        return False, result.get("Msg")

    async def _post_with_fallback(self, db: Session, api_code: str, api_name: str, payload_data: dict | list, specific_url: str = None):
        """
        核心发送方法，包含断网降级策略
        """
        # 1. 严格按照接口文档要求的 JSON 格式组装数据 
        full_payload = {
            "ApiCode": api_code,
            "ApiName": api_name,
            "Data": payload_data
        }
        
        url = specific_url if specific_url else self.post_url

        try:
            # 2. 尝试发送网络请求 (设置 5 秒超时)
            async with httpx.AsyncClient() as client:
                response = await client.post(url, json=full_payload, timeout=5.0)
                response.raise_for_status()
                
                result = response.json()
                # 3. 校验返回标识，Status 为 "S" 才算成功（大小写不敏感）
                if self._is_success_status(result):
                    return True, result.get("Data")
                else:
                    logger.error(f"MES 平台返回业务错误: {result.get('Msg')}")
                    # 业务错误通常不需要进入重试队列（如参数校验失败），直接返回
                    return False, result.get("Msg")

        except (httpx.RequestError, httpx.TimeoutException) as e:
            # 4. 断网容错：网络不通时，将请求压入离线重传队列 [cite: 76, 554]
            logger.warning(f"网络异常，请求已存入离线队列。API: {api_name}, 错误: {str(e)}")
            offline_task = OfflineRetryQueue(
                api_code=api_code,
                api_name=api_name,
                payload=json.dumps(full_payload, ensure_ascii=False)
            )
            db.add(offline_task)
            db.commit()
            return False, "Network Offline - Queued"

    # ================= 具体的业务调用方法 =================

    async def report_device_status(self, db: Session, data: dict):
        """上报设备状态 (开机、异常等)"""
        # 接口编码固定值: common_001 [cite: 463]
        return await self._post_with_fallback(
            db, "common_001", "DeviceStatusV2", data, f"{self.base_url}/api/DeviceStatusV2"
        )

    async def report_exp_start(self, db: Session, data: dict):
        """上报开工信息"""
        # 接口编码固定值: common_002 [cite: 504]
        return await self._post_with_fallback(
            db, "common_002", "ExpStart", data, f"{self.base_url}/api/ExpStartV2"
        )

    async def upload_process_data(self, db: Session, data_list: list):
        """按频率上传过程数据 (温度、氧含量等)"""
        # 接口编码固定值: NetBelt_001 [cite: 610]
        return await self._post_with_fallback(
            db, "NetBelt_001", "NetBeltDetail", data_list
        )
        
    async def report_exp_end(self, db: Session, data: dict):
        """上报完工信息"""
        # 接口编码固定值: common_003 [cite: 578]
        return await self._post_with_fallback(
            db, "common_003", "ExpEnd", data, f"{self.base_url}/api/ExpEnd"
        )

    # ================= 查询类接口（用于开工前从平台拉取工单/工序） =================
    async def get_user(self, number_or_name: str):
        """
        GET /api/User?NumberOrName=xxxx
        用于解析操作员编号/姓名
        """
        url = f"{self.base_url}/api/User"
        try:
            async with httpx.AsyncClient() as client:
                response = await client.get(url, params={"NumberOrName": number_or_name}, timeout=5.0)
                response.raise_for_status()
                result = response.json()
        except (httpx.RequestError, httpx.TimeoutException) as e:
            return False, str(e)

        if self._is_success_status(result):
            return True, result.get("Data")
        return False, result.get("Msg")

    async def get_items_of_batch_tech(self, work_id: str):
        """
        GET /api/ItemsOfBatchTech?WorkId=xxxx
        返回工单基础信息 + 工序列表（ExpItems）
        """
        url = f"{self.base_url}/api/ItemsOfBatchTech"
        try:
            async with httpx.AsyncClient() as client:
                response = await client.get(url, params={"WorkId": work_id}, timeout=5.0)
                response.raise_for_status()
                result = response.json()
        except (httpx.RequestError, httpx.TimeoutException) as e:
            return False, str(e)

        if self._is_success_status(result):
            return True, result.get("Data")
        return False, result.get("Msg")

    async def list_exp_programs(self, device_id: str, product_num: str | None = None):
        """
        获取程序列表：
        GET /api/ExpProgram?deviceId=xxxxxx&productNum=xxx
        """
        url = f"{self.base_url}/api/ExpProgram"
        params: dict[str, str] = {"deviceId": device_id}
        if product_num:
            params["productNum"] = product_num

        try:
            async with httpx.AsyncClient() as client:
                response = await client.get(url, params=params, timeout=5.0)
                response.raise_for_status()
                result = response.json()
        except (httpx.RequestError, httpx.TimeoutException) as e:
            return False, str(e)

        if self._is_success_status(result):
            return True, result.get("Data")
        return False, result.get("Msg")

    async def get_exp_program(
        self,
        device_id: str,
        product_num: str | None = None,
        *,
        program_name: str | None = None,
        program_id: str | None = None,
    ):
        """
        下载程序内容（GetExpProgram）：
        GET /api/ExpProgram?deviceId=xxxx&productNum=xxx&programName=xxx
        或 GET /api/ExpProgram?deviceId=xxxx&id=xxx
        """
        url = f"{self.base_url}/api/ExpProgram"
        params: dict[str, str] = {"deviceId": device_id}
        if program_id:
            params["id"] = program_id
        else:
            if not program_name:
                return False, "program_name 或 program_id 不能为空"
            params["productNum"] = product_num or ""
            params["programName"] = program_name

        try:
            async with httpx.AsyncClient() as client:
                response = await client.get(url, params=params, timeout=5.0)
                response.raise_for_status()
                result = response.json()
        except (httpx.RequestError, httpx.TimeoutException) as e:
            return False, str(e)

        if not self._is_success_status(result):
            return False, result.get("Msg")

        data = result.get("Data")
        if isinstance(data, list) and data:
            return True, data[0]
        return True, None

    async def add_device(
        self,
        db: Session,
        *,
        device_id: str,
        post_data_domain: str,
        dev_status_url: str,
        old_device_id: str | None = None,
        ip: str | None = None,
    ) -> bool:
        """
        设置设备编号/接口地址（文档 common_004 /api/Device）
        """
        payload = {
            "OldDeviceId": old_device_id or "",
            "DeviceId": device_id,
            "IP": ip or "",
            "DevStatusUrl": dev_status_url,
            "PostDataDomain": post_data_domain,
        }

        try:
            ok, _ = await self._post_with_fallback(
                db,
                "common_004",
                "AddDevice",
                payload,
                f"{self.base_url}/api/Device",
            )
            return bool(ok)
        except Exception:
            return False

    async def upload_exp_file_once(
        self,
        payload: dict,
        file_path: str,
    ) -> bool:
        """
        上传单个文件（仅尝试一次，不入队列），给离线重试任务使用。
        payload: {ExpStartId, DeviceId, SN, ProcessNo, FileType, ...}
        """
        url = f"{self.base_url}/api/ExpFile"
        try:
            file_p = Path(file_path)
            if not file_p.exists():
                return False
            async with httpx.AsyncClient() as client:
                with file_p.open("rb") as f:
                    # httpx: files 通过 tuple(name, content)
                    files = {"file": (file_p.name, f.read())}
                    response = await client.post(url, data=payload, files=files, timeout=10.0)
                    response.raise_for_status()
                    result = response.json()
        except (httpx.RequestError, httpx.TimeoutException, OSError):
            return False

        return self._is_success_status(result)

    async def upload_exp_file(
        self,
        db: Session,
        *,
        exp_start_id: str,
        device_id: str,
        sn: str,
        process_no: str,
        file_type: int,
        local_path: str,
        api_name: str = "ExpFile",
    ) -> bool:
        """
        上传 BG/QX 报告文件；失败会入 OfflineRetryQueue。
        """
        url = f"{self.base_url}/api/ExpFile"
        payload = {
            "ExpStartId": exp_start_id,
            "DeviceId": device_id,
            "SN": sn,
            "ProcessNo": process_no,
            "FileType": str(file_type),
        }

        try:
            file_p = Path(local_path)
            if not file_p.exists():
                return False
            async with httpx.AsyncClient() as client:
                with file_p.open("rb") as f:
                    files = {"file": (file_p.name, f.read())}
                    response = await client.post(url, data=payload, files=files, timeout=10.0)
                    response.raise_for_status()
                    result = response.json()

            return self._is_success_status(result)
        except (httpx.RequestError, httpx.TimeoutException) as e:
            offline_payload = {
                **payload,
                "local_path": local_path,
            }
            offline_task = OfflineRetryQueue(
                api_code="",
                api_name=api_name,
                payload=json.dumps(offline_payload, ensure_ascii=False),
            )
            db.add(offline_task)
            db.commit()
            logger.warning(f"上传 ExpFile 失败，已入离线队列: {str(e)}")
            return False