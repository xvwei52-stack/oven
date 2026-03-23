from HslCommunication import ModbusTcpNet, OperateResult
import logging

class PLCDriver:
    def __init__(self, ip="192.168.250.2", port=9600):
        # 初始化 Modbus-TCP 客户端 
        self.plc = ModbusTcpNet(ip, port)
        # 欧姆龙常用的字节序通常是 CD AB (Little-Endian) 或 AB CD，可在调试时通过 DataFormat 调整
        # self.plc.DataFormat = HslCommunication.Core.DataFormat.CDAB 

    def connect(self):
        """连接 PLC"""
        result = self.plc.ConnectServer()
        if result.IsSuccess:
            print("PLC 连接成功 ")
            return True
        else:
            print(f"PLC 连接失败: {result.Message}")
            return False

    def read_all_parameters(self) -> dict:
        """根据点位表批量读取参数"""
        if not self.plc.ConnectServer().IsSuccess:
            return {}

        data = {}
        try:
            # 1. 读取温区 1-11 的实际值 (D100 - D120) 
            # ReadFloat 第一个参数是地址，第二个参数是读取个数。
            # 连续读取 11 个 Float (每个占 2 个寄存器)，总长度 22
            temp_res = self.plc.ReadFloat("D100", 11)
            if temp_res.IsSuccess:
                for i, val in enumerate(temp_res.Content):
                    data[f"ActualTemp{i+1}"] = round(val, 2)
            
            # 2. 读取氧浓度转换值 (D218) 
            o2_res = self.plc.ReadFloat("D218", 1)
            if o2_res.IsSuccess:
                val_o2 = round(o2_res.Content[0], 2)
                # 文档要求 ActualO1~ActualO5 必填；若 PLC 仅返回一个值，则复制映射
                data.update({f"ActualO{i}": val_o2 for i in range(1, 6)})

            # 3. 读取露点温度 (D226) 
            ld_res = self.plc.ReadFloat("D226", 1)
            if ld_res.IsSuccess:
                val_ld = round(ld_res.Content[0], 2)
                # 文档要求 ActualLD1~ActualLD5 必填；若 PLC 仅返回一个值，则复制映射
                data.update({f"ActualLD{i}": val_ld for i in range(1, 6)})

            # 4. 读取网带速度实际值 (D222) 
            speed_res = self.plc.ReadFloat("D222", 1)
            if speed_res.IsSuccess:
                data["Speed"] = round(speed_res.Content[0], 2)

            return data
        except Exception as e:
            logging.error(f"读取 PLC 出错: {e}")
            return {}
        finally:
            self.plc.ConnectClose()

    def get_execution_status(self):
        """读取程序执行状态位"""
        # D432: 程序执行开始, D434: 程序执行停止 
        start_flag = self.plc.ReadInt16("D432").Content
        stop_flag = self.plc.ReadInt16("D434").Content
        return {"start": start_flag == 1, "stop": stop_flag == 1}