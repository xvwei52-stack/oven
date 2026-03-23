import paho.mqtt.client as mqtt
import json

class MQTTService:
    def __init__(self, broker="127.0.0.1", port=1883):
        self.client = mqtt.Client()
        self.broker = broker
        self.port = port

    def connect(self):
        try:
            self.client.connect(self.broker, self.port, 60)
            self.client.loop_start() # 开启后台循环
        except Exception as e:
            print(f"MQTT 连接失败: {e}")

    def publish_telemetry(self, data: dict):
        """发布实时遥测数据"""
        # 主题建议：设备编号/telemetry
        topic = "device/87261699027/telemetry" 
        self.client.publish(topic, json.dumps(data))

mqtt_service = MQTTService()
mqtt_service.connect()