from sqlalchemy import Column, Integer, String, Float, DateTime, Text, Boolean
from sqlalchemy.orm import declarative_base
from datetime import datetime

Base = declarative_base()

# 1. 工单/加工任务记录表
class WorkOrderRecord(Base):
    __tablename__ = "work_order_records"
    
    # 本地自增主键
    id = Column(Integer, primary_key=True, index=True)
    
    # 核心枢纽：任务ID (开工上报时厂部返回，或者断网时本地生成的 GUID)
    exp_start_id = Column(String(50), unique=True, index=True, nullable=False) 
    
    # 工单基础信息
    sn = Column(String(50), index=True)             # 流转卡号/工单号
    product_num = Column(String(50))                # 产品工号
    product_name = Column(String(100))              # 产品名称
    drawing_no = Column(String(50))                 # 图号
    batch = Column(String(50))                      # 批次
    process_no = Column(String(20))                 # 工序号
    item_name = Column(String(50))                  # 工序名称
    
    # 数量与状态
    qty = Column(Integer)                           # 计划生产数量
    exp_qty = Column(Integer)                       # 实际生产数量
    exp_status = Column(String(10), default="0")    # 状态：-1异常, 0加工开始, 1加工完成, 2暂停
    
    # 时间与人员
    start_ts = Column(DateTime, default=datetime.now)
    start_exper_id = Column(String(50))             # 开工人员
    end_ts = Column(DateTime, nullable=True)
    end_exper_id = Column(String(50), nullable=True)
    
    # 工艺参数 (存储 JSON 字符串)
    parameter_actual = Column(Text)                 # 设定工艺参数
    
    # 上传状态标识 (用于断网续传)
    is_start_uploaded = Column(Boolean, default=False) # 开工是否上报成功
    is_end_uploaded = Column(Boolean, default=False)   # 完工是否上报成功
    is_file_uploaded = Column(Boolean, default=False)  # 报告文件是否上传成功

# 2. 高频过程数据表
class ProcessData(Base):
    __tablename__ = "process_data"
    
    id = Column(Integer, primary_key=True, autoincrement=True)
    exp_start_id = Column(String(50), index=True)   # 关联任务ID
    sn = Column(String(50))                         # 冗余流转卡号方便查询
    process_no = Column(String(20))                 # 冗余工序号
    
    # 11个温区实际温度
    temp_1 = Column(Float); temp_2 = Column(Float); temp_3 = Column(Float)
    temp_4 = Column(Float); temp_5 = Column(Float); temp_6 = Column(Float)
    temp_7 = Column(Float); temp_8 = Column(Float); temp_9 = Column(Float)
    temp_10 = Column(Float); temp_11 = Column(Float)
    
    # 5个氧含量
    o2_1 = Column(Float); o2_2 = Column(Float); o2_3 = Column(Float)
    o2_4 = Column(Float); o2_5 = Column(Float)
    
    # 5个露点
    ld_1 = Column(Float); ld_2 = Column(Float); ld_3 = Column(Float)
    ld_4 = Column(Float); ld_5 = Column(Float)
    
    speed = Column(Float)                           # 网带实际速度
    ts = Column(DateTime, default=datetime.now)     # 本地采集时间
    
    # 断网续传标识
    is_uploaded = Column(Boolean, default=False)    # 此条记录是否已成功推给 MES

# 3. 离线请求重传队列 (专门存发送失败的 API 请求)
class OfflineRetryQueue(Base):
    __tablename__ = "offline_retry_queue"
    
    id = Column(Integer, primary_key=True, autoincrement=True)
    api_code = Column(String(50))                   # 如 common_001, NetBelt_001
    api_name = Column(String(50))                   # 如 DeviceStatusV2, NetBeltDetail
    payload = Column(Text)                          # 完整的 JSON 请求体字符串
    created_at = Column(DateTime, default=datetime.now)
    retry_count = Column(Integer, default=0)        # 重试次数
    is_success = Column(Boolean, default=False)     # 是否最终成功


# 4. 报告文件记录（BG/QX）: 断网/失败后可重传
class ReportFileRecord(Base):
    __tablename__ = "report_file_records"

    id = Column(Integer, primary_key=True, autoincrement=True)
    exp_start_id = Column(String(50), index=True, nullable=False)
    file_type_code = Column(String(10), index=True, nullable=False)  # "BG" / "QX"
    seq = Column(Integer, nullable=False)  # 三位流水的序号（不含前缀）
    local_path = Column(Text, nullable=False)  # 本地文件绝对路径
    is_uploaded = Column(Boolean, default=False)
    created_at = Column(DateTime, default=datetime.now)


# 5. 工艺参数配置（用于生成 PramaterActual JSON 字符串）
class ProcessParameterRecord(Base):
    __tablename__ = "process_parameter_records"

    id = Column(Integer, primary_key=True, autoincrement=True)
    work_id = Column(String(50), index=True, nullable=False)  # 前端扫描得到的 WorkID
    device_id = Column(String(50), index=True, nullable=True)

    # 直接存“PramaterActual”的 JSON 字符串，后续开工上报直接复用
    pramater_actual = Column(Text, nullable=False)

    # 原始参数（便于排查/展示），例如 {"D300": 100.0, ...}
    parameters_raw = Column(Text, nullable=True)

    is_deleted = Column(Boolean, default=False)
    created_at = Column(DateTime, default=datetime.now)
    updated_at = Column(DateTime, default=datetime.now)


# 6. WorkID -> 当前一次工单运行会话映射（用于结束时再次扫描同一 WorkID）
class WorkOrderSessionRecord(Base):
    __tablename__ = "work_order_session_records"

    id = Column(Integer, primary_key=True, autoincrement=True)
    work_id = Column(String(50), index=True, nullable=False)
    exp_start_id = Column(String(50), index=True, nullable=False)
    created_at = Column(DateTime, default=datetime.now)
    ended_at = Column(DateTime, nullable=True)


# 7. 设备自身配置（设备编号/数据采集系统接口地址/查询设备状态接口地址）
class DeviceConfigRecord(Base):
    __tablename__ = "device_config_records"

    id = Column(Integer, primary_key=True, autoincrement=True)
    # 18位数字设备编号
    device_id = Column(String(18), index=True, nullable=False)
    # 数据采集系统接口地址（设备端用于写入采集数据等）
    post_data_domain = Column(Text, nullable=False)
    # 查询设备状态接口地址（数据采集平台拉取时）
    dev_status_url = Column(Text, nullable=False)

    ip = Column(Text, nullable=True)  # 可选：设备IP
    created_at = Column(DateTime, default=datetime.now)
    updated_at = Column(DateTime, default=datetime.now)