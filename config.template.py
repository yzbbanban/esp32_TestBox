# config.template.py - 配置文件模版（提交到 Git）
WIFI_SSID = "your_wifi_ssid_here"
WIFI_PASS = "your_wifi_password_here"

# 本地联调填 Mac 局域网 IP；云端部署填你的服务器域名或公网 IP（如 "box.example.com"）
MQTT_BROKER = "192.168.X.X"
MQTT_PORT = 1883
MQTT_CLIENT_ID = "esp32_smart_box"

# 云端部署强烈建议设置与服务器一致的 MQTT 账号密码；本地匿名联调留空即可
MQTT_USER = ""
MQTT_PASS = ""

# 局域网自动发现：本地连 Mac 设为 True；连云服务器时设为 False
AUTO_DISCOVER = True

DEFAULT_CONFIG = {
    "t_max": 32.0,
    "t_min": 18.0,
    "h_max": 80.0,
    "h_min": 30.0,
}
