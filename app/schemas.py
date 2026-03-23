from pydantic import BaseModel
from typing import Any, Optional

# ---- 基础请求格式 (MES 要求的标准信封) ----
class MESBaseRequest(BaseModel):
    ApiCode: str
    ApiName: str
    Data: dict | list

# ---- 1. 开工上报 (ExpStartV2) [cite: 506] ----
class ExpStartData(BaseModel):
    Id: Optional[str] = ""                          # 联网留空，断网传本地GUID
    DeviceId: str
    SN: str
    ProductNum: str
    ProductName: str
    DrawingNo: str
    Batch: str
    Qty: int
    ProcessNo: str
    ItemName: str
    ExpQty: int
    StartTs: str                                    # 格式: yyyy-MM-dd HH:mm:ss
    StartExperID: str
    ExpStatus: str = "0"
    ProgramName: Optional[str] = ""
    PramaterActual: str                             # JSON 字符串

# ---- 2. 过程数据采集 (NetBeltDetail)  ----
class NetBeltDetailItem(BaseModel):
    ExpStartId: str
    DeviceId: str
    SN: str
    ProcessNo: str
    ActualTemp1: str; ActualTemp2: str; ActualTemp3: str
    ActualTemp4: str; ActualTemp5: str; ActualTemp6: str
    ActualTemp7: str; ActualTemp8: str; ActualTemp9: str
    ActualTemp10: str; ActualTemp11: str
    ActualO1: str; ActualO2: str; ActualO3: str
    ActualO4: str; ActualO5: str
    ActualLD1: str; ActualLD2: str; ActualLD3: str
    ActualLD4: str; ActualLD5: str
    Speed: str
    Ts: str                                         # 格式: yyyy-MM-dd HH:mm:ss

# ---- 3. 完工上报 (ExpEnd) [cite: 580] ----
class ExpEndData(BaseModel):
    ExpStartId: str
    DeviceId: str
    SN: str
    ProcessNo: str
    EndTs: str
    EndExperID: str
    ExpStatus: str = "1"
    WorkHour: Optional[float] = None
    ExpQty: int
    QualifyNumber: Optional[int] = None
    FailureNumber: Optional[int] = None

# ---- 4. 设备被动状态响应 (GET /api/DeviceStatus) [cite: 825] ----
class DeviceStatusData(BaseModel):
    DeviceId: str
    DeviceStatus: str
    TS: str

class DeviceStatusResponse(BaseModel):
    Status: str
    Msg: str
    Data: Optional[DeviceStatusData] = None


class StandardResponse(BaseModel):
    Status: str
    Msg: str
    Data: Optional[Any] = None


# 工艺参数 CRUD（生成 PramaterActual 用）
class ProcessParameterUpsertRequest(BaseModel):
    # 例如 {"D300": 95.5, "D302": 95.5, "D334": 100.0, "D340": 1.23}
    parameters: dict[str, float]


# ===========================
# 开工：WorkID 查询与确认
# ===========================
class WorkIdOnlyConfirmStartRequest(BaseModel):
    # 工人（开工人员）
    StartExperID: str

    # 允许前端选择/修改当前工序
    ProcessNo: str | None = None

    # 允许前端修改实际数量（ExpQty）
    ExpQty: int | None = None


class WorkIdProgramRequest(BaseModel):
    # 前端可选传 ProcessNo，用于后端自动选择程序
    ProcessNo: str | None = None
    # 是否把 ProgramContent 返回给前端（可能较大）
    include_content: bool = True


class WorkIdEndRequest(BaseModel):
    end_exper_id: str


# 设备配置：设备编号/采集平台接口地址/查询设备状态接口地址
class DeviceConfigUpsertRequest(BaseModel):
    # 18位数字设备编号
    device_id: str
    # 数据采集系统接口地址（PostDataDomain）
    post_data_domain: str
    # 查询设备状态接口地址（DevStatusUrl）
    dev_status_url: str
    # 修改设备编号时可用：旧设备编号
    old_device_id: str | None = None


class ManualUploadProcessDataRequest(BaseModel):
    # 每次上传条数（NetBeltDetail Data 是数组）
    batch_size: int | None = 50