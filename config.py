# config.template.py - 配置文件模版（提交到 Git）
WIFI_SSID = "chuachua"
WIFI_PASS = "19910429"
MQTT_BROKER = "esp.uuabb.cn"
MQTT_PORT = 1883
MQTT_CLIENT_ID = "esp32_smart_box"
MQTT_USER = "esp32"
MQTT_PASS = "esp32_testbox"
AUTO_DISCOVER = False
DEFAULT_CONFIG = {
    "t_max": 32.0,
    "t_min": 18.0,
    "h_max": 80.0,
    "h_min": 30.0
}