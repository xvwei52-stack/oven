# 网带氧化炉后端接口文档（v1）

> 说明：本文档基于当前仓库 `app/api/endpoints.py` 的实际路由整理，便于前端与其他后端对接。  
> 服务为 FastAPI，无鉴权（当前实现未加 JWT/Token）。

---

## 1. 服务运行信息

- 服务端：FastAPI
- 默认端口：`8000`（`app/main.py` 中 `uvicorn.run(..., port=$PORT or 8000)`）
- 接口基地址（示例）：`http://<device-ip>:8000`

---

## 2. 通用约定

### 2.1 响应结构

- 除了 `GET /api/DeviceStatus` 外，大多数接口返回形如：
  - `{"status":"success"|"failed"|"not_found"|..., ...}`
- `GET /api/DeviceStatus` 返回 `StandardResponse`：
  - `{"Status": "S|E", "Msg": "...", "Data": {...}|null}`

### 2.2 状态/队列相关

- 定时采集/上传：`scheduler.py`
  - 采集：写入本地数据库 `process_data`
  - 定时上传：将 `process_data.is_uploaded=false` 的记录批量上传到 MES 平台（NetBeltDetail）
  - 上传失败的 JSON 请求：写入 `offline_retry_queue`（自动重试）
- 手动上传：支持“只上传未上传的数据”，成功才置位 `is_uploaded=true`

---

## 3. 设备配置（设备编号/接口地址）

### 3.1 获取设备配置

- **GET** `/device/config`

响应示例：
```json
{
  "status": "success",
  "device_id": "999999999000532487",
  "post_data_domain": "http://192.168.101.65:8098/",
  "dev_status_url": "http://192.168.80.xxx:xxxx/api/DeviceStatus?DeviceId=...",
  "ip": "可选"
}
```

`device_config_records` 没有记录时返回：
```json
{
  "status": "not_found",
  "device_id": null,
  "post_data_domain": null,
  "dev_status_url": null
}
```

### 3.2 修改/新增设备配置（并上传到采集系统）

- **POST** `/device/config`

请求体：`DeviceConfigUpsertRequest`
| 字段 | 类型 | 必填 | 说明 |
|---|---:|---:|---|
| device_id | string | Y | 18位数字设备编号 |
| post_data_domain | string | Y | 数据采集系统的 `PostDataDomain`（设备写入数据用） |
| dev_status_url | string | Y | 查询设备状态接口地址（`DevStatusUrl`） |
| old_device_id | string | N | 修改时旧设备编号（不填则自动从最新配置推断） |

额外约束：
- 只要存在未结束的工单会话（`work_order_session_records.ended_at IS NULL`），则返回 `409`，禁止编辑。

成功响应示例：
```json
{ "status": "success", "device_id": "999999999000532487" }
```

---

## 4. 工艺参数（PramaterActual）增删改查

> 后端根据 PLC 写入映射 `PLC_WRITE_MAP` 生成 `PramaterActual`（JSON 字符串）。  
> 前端只需填写需要设置的 D 地址及其值（或按环境变量决定是否必须全量）。

### 4.1 新增/更新工艺参数

- **POST** `/process-parameters/{work_id}`

请求体：`ProcessParameterUpsertRequest`
| 字段 | 类型 | 必填 | 说明 |
|---|---:|---:|---|
| parameters | object | Y | `{ "D300": 95.5, "D302": 95.5, ... }` |

响应示例：
```json
{
  "status": "success",
  "work_id": "4000006685",
  "pramater_actual": "{\"温区1SV\":95.5,...}"
}
```

### 4.2 查询工艺参数

- **GET** `/process-parameters/{work_id}`

返回示例：
```json
{
  "status": "success",
  "work_id": "...",
  "device_id": "....",
  "pramater_actual": "{\"温区1SV\":...}",
  "parameters_raw": "{\"D300\":95.5,...}"
}
```

未找到：
```json
{ "status":"not_found", "work_id":"...", "pramater_actual": null }
```

### 4.3 删除工艺参数

- **DELETE** `/process-parameters/{work_id}`

响应示例：
```json
{ "status": "success", "work_id": "..." }
```

---

## 5. 开工：WorkID 预查询与确认（前端只传 WorkID）

### 5.1 扫描 WorkID 后预查询（工单基础信息/建议当前工序/建议程序名）

- **POST** `/work-orders/prepare/{work_id}`

响应示例（关键字段）：
```json
{
  "status": "success",
  "work_id": "4000006685",
  "order": {
    "SN": "4000017394/02",
    "ProductNum": "780#J",
    "ProductName": "线圈组(27V)",
    "DrawingNo": "RY5.680.259",
    "Batch": "24013"
  },
  "suggested_current": {
    "ProcessNo": "5",
    "ItemName": "准备",
    "Qty": 208,
    "ExpQty": 208
  },
  "suggested_program": { "ProgramName": "..." },
  "exp_items": [ { "ProcessNo":"5", "ItemName":"...", "StartAmount":208, ... }, ... ]
}
```

> 说明：当前实现的“建议当前工序”选择策略是按 `SequenceNo` 升序取第一个。若需“取当前进行项/取进行中项”，需要你补充与平台的判定规则。

### 5.2 开工确认（发送 ExpStartV2，并触发 DeviceStatusV2 程序执行开始）

- **POST** `/work-orders/start-by-workid/{work_id}`

请求体：`WorkIdOnlyConfirmStartRequest`
| 字段 | 类型 | 必填 | 说明 |
|---|---:|---:|---|
| StartExperID | string | Y | 开工人员编号 |
| ProcessNo | string | N | 可选：工序号（若不传则使用预查询建议） |
| ExpQty | int | N | 可选：实际数量（若不传则使用建议数量） |

前置条件：
- 必须先调用 `POST /process-parameters/{work_id}` 保存工艺参数，否则会返回 `400`。

成功响应示例：
```json
{
  "status": "success",
  "msg": "开工成功",
  "exp_start_id": "c76fd7f5c67d42c49f0bd9e4b8226905",
  "is_offline": false,
  "ProcessNo": "5",
  "ExpQty": 208,
  "ProgramName": "..."
}
```

> `is_offline=true` 表示断网/失败，本地生成 `exp_start_id` 并进入离线队列重试。

---

## 6. 程序获取（用于前端/本地执行）

- **POST** `/work-orders/program/{work_id}`

请求体：`WorkIdProgramRequest`
| 字段 | 类型 | 必填 | 说明 |
|---|---:|---:|---|
| ProcessNo | string | N | 可选：指定工序号 |
| include_content | boolean | N | 默认 `true`：是否返回 `ProgramContent`（可能较大） |

响应示例：
```json
{
  "status": "success",
  "work_id": "...",
  "selected": { "ProcessNo": "5", "ItemName": "..." },
  "ProgramName": "...",
  "program": {
    "Id": "...",
    "ProgramName": "...",
    "ProgramType": "0|1",
    "ProductNum": "...",
    "DeviceId": "...",
    "ProgramContent": "json字符串或Base64文件流(视ProgramType)"
  }
}
```

---

## 7. 完工：结束工单（可按 WorkID 再次扫描）

### 7.1 完工（使用 exp_start_id）

- **POST** `/work-orders/end/{exp_start_id}`

请求参数：
- 路径参数：`exp_start_id`（string）
- 请求体：FastAPI 当前实现直接接收 `end_exper_id: str`（即 `?end_exper_id=...` 或在请求体中传参，建议前端按 query 传）。

成功后动作（后端负责）：
1. `ExpEnd` 上传
2. 补传该工单未上传完成的 `NetBeltDetail`
3. 生成并上传：
   - BG 报表（Excel）
   - QX 曲线（图片）
   - 上传走 `POST /api/ExpFile`（form-data，`FileType=2`）
4. 程序执行结束状态上报 `DeviceStatusV2`（DevStatus=7）

返回：未在文档中做固定字段整理（当前工程里走通用返回结构/无额外字段），建议以后端确认实际响应后再固化。

### 7.2 完工（使用 WorkID）

- **POST** `/work-orders/end-by-workid/{work_id}`

请求体：`WorkIdEndRequest`
| 字段 | 类型 | 必填 | 说明 |
|---|---:|---:|---|
| end_exper_id | string | Y | 结束人编号 |

响应：
```json
{ "status":"success", "msg":"完工打卡完成", "exp_start_id":"..." }
```

> 说明：本接口会先查 `work_order_session_records` 找最近未结束的会话对应 `exp_start_id`，然后调用 `/work-orders/end/{exp_start_id}`。

---

## 8. 手动重传：上传未上传的生产采集数据（按 exp_start_id 或 work_id）

> 客户要求：对“未上传的生产采集数据”支持手动上传。

### 8.1 按 exp_start_id 手动上传

- **POST** `/work-orders/manual-upload-process-data/{exp_start_id}`

请求体：`ManualUploadProcessDataRequest`
| 字段 | 类型 | 必填 | 说明 |
|---|---:|---:|---|
| batch_size | int | N | 每批上传条数，默认 `50` |

返回示例：
```json
{ "status":"success", "exp_start_id":"...", "uploaded":123, "remaining":0 }
```

上传规则：
- 只上传 `process_data.is_uploaded=false` 的记录
- 上传成功的记录才置位 `is_uploaded=true`
- 上传失败不写入离线队列（下一次可继续手动重传）

### 8.2 按 work_id 手动上传

- **POST** `/work-orders/manual-upload-process-data-by-workid/{work_id}`

请求体同上：`ManualUploadProcessDataRequest`

逻辑：
- 按 `work_id` 查最近未结束会话（否则取最近已结束会话）
- 得到对应 `exp_start_id` 后调用同一套上传逻辑

---

## 9. 设备状态被动查询（供采集平台拉取）

- **GET** `/api/DeviceStatus`

响应：`StandardResponse`
```json
{
  "Status": "S|E",
  "Msg": "成功或错误原因",
  "Data": { "DeviceId":"...", "DeviceStatus":"0/1/...", "TS":"yyyy-MM-dd HH:mm:ss" }
}
```

> 当前实现中 `DeviceStatus` 可能是占位逻辑（工程内有 TODO：后续可接 PLC 状态或取最后状态）。

---

## 10. 业务对接要点（给前端与第三方后端）

### 10.1 推荐前端操作顺序（全流程）

1. **设备配置（管理员）**
   - `POST /device/config` 写入设备编号与接口地址，并上传到采集系统
   - 若设备工作中（存在未结束会话），接口返回 `409` 禁止编辑
2. **扫描二维码/条码获取 WorkID**
3. **工单预查询**
   - `POST /work-orders/prepare/{work_id}` 获取工单基础信息、工序列表、建议工序与建议程序名
4. **工艺参数**
   - 前端填写工艺参数 Dxx 值后：`POST /process-parameters/{work_id}`
   - 后端生成 `PramaterActual`（JSON 字符串），存库供开工使用
5. **开工确认**
   - `POST /work-orders/start-by-workid/{work_id}` 传 `StartExperID`，可选 `ProcessNo/ExpQty`
   - 后端调用 MES：`ExpStartV2`
   - 并上报：`DeviceStatusV2 DevStatus=6`（程序执行开始）
6. **加工过程中采集/定时上传**
   - 后端 `scheduler` 周期性从 PLC 读取实际温度/氧/露点/速度并落库 `process_data`
   - 定时自动上传：`NetBeltDetail`
7. **完工**
   - 操作员再次扫描二维码（work_id）并输入结束人
   - `POST /work-orders/end-by-workid/{work_id}`
   - 后端执行：`DeviceStatusV2 DevStatus=7`、`ExpEnd`、补传未上传的 `NetBeltDetail`、生成 BG/QX 并上传 `ExpFile`
8. **断网/失败补传**
   - 若部分 `process_data` 未上传成功：
     - `POST /work-orders/manual-upload-process-data-by-workid/{work_id}` 或按 `exp_start_id` 手动补传

### 10.2 对接到 MES 平台的接口（后端内部已实现）

后端与 MES/采集系统通过统一信封 `{"ApiCode","ApiName","Data":...}` 交互，核心接口包括：

- `POST /api/PostData`（用于上报）
  - `common_004 AddDevice`（设备配置上传）
  - `common_002 ExpStartV2`（开工上报）
  - `NetBelt_001 NetBeltDetail`（过程数据上传）
  - `common_003 ExpEnd`（完工上报）
  - `common_001 DeviceStatusV2`（设备状态上报）
- `POST /api/ExpFile`（form-data，上传 BG/QX）

### 10.3 关键数据字段（NetBeltDetail）

每一条采集记录上传时，`NetBeltDetail` Data 对象必须包含：

- `ExpStartId, DeviceId, SN, ProcessNo`
- `ActualTemp1..ActualTemp11`
- `ActualO1..ActualO5`
- `ActualLD1..ActualLD5`
- `Speed`
- `Ts (yyyy-MM-dd HH:mm:ss)`

---

## 11. 备注/待对齐项（建议验收前确认）

- `GET /api/DeviceStatus` 当前 `DeviceStatus` 可能仍是简化值；如验收要求严格，请接 PLC 状态位或取最后写入状态。
- “建议当前工序”选择规则：当前按 `SequenceNo` 最小值；若平台有“当前进行项”的标识字段，需要调整。
- BG/QX Excel 与图片模板：当前生成是“可用版”，如验收要求字段列完全一致，需要继续把 Excel 模板列补齐到文档模板。

