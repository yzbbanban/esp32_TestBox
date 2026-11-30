import time
import network
import json
import os
from machine import Pin, SPI
import dht
import st7789
import config
from umqtt.simple import MQTTClient
import ntptime
import neopixel  # 新增：引入 RGB 彩灯控制库

# ==========================================
# 1. 硬件初始化区域
# ==========================================
dht_sensor = dht.DHT11(Pin(4))

# SPI 彩屏初始化 (沿用原接线: SCL=12, SDA=11, DC=9, RST=10, CS=8)
# GMT020-02-8P: 2.0寸 IPS 彩屏，分辨率 240x320，驱动芯片 ST7789
spi = SPI(1, baudrate=20000000, polarity=0, phase=0, sck=Pin(12), mosi=Pin(11))
tft = st7789.ST7789(
    spi,
    dc=Pin(9, Pin.OUT),
    rst=Pin(10, Pin.OUT),
    cs=Pin(8, Pin.OUT),
    width=240,
    height=320,
    rotation=0,  # 0: 竖屏(240x320); 若需倒置可改为 2
)

# 新增：初始化板载 RGB 彩灯
# 注意：ESP32-S3 的板载灯引脚通常是 48 或 38，如果不亮可以把 48 改成 38 试试
RGB_PIN = 48
np = neopixel.NeoPixel(Pin(RGB_PIN), 1)

# 默认全局阈值
sys_config = {"t_min": 15, "t_max": 30, "h_min": 40, "h_max": 80}


def set_led_color(r, g, b):
    """设置 RGB 灯的颜色，参数范围 0-255 (建议调低点防刺眼)"""
    np[0] = (r, g, b)
    np.write()


def draw_boot_screen(status_text):
    """开机/联网等待画面"""
    tft.fill(st7789.DARK_BG)
    tft.fill_rect(0, 0, 240, 42, st7789.BLUE)
    tft.text_scaled("ESP32 MONITOR", 16, 13, st7789.WHITE, scale=2)
    tft.text_scaled(status_text, 16, 140, st7789.YELLOW, scale=2)
    tft.show()


def draw_dashboard(time_str, t, h, current_state, ip):
    """绘制 240x320 彩色温湿度监控仪表盘"""
    tft.fill(st7789.DARK_BG)

    # 1. 顶部状态与时间栏
    header_color = st7789.RED if current_state != "NORMAL" else st7789.BLUE
    tft.fill_rect(0, 0, 240, 44, header_color)
    tft.text_scaled(f"TIME {time_str}", 16, 14, st7789.WHITE, scale=2)

    # 2. 温度卡片
    tft.fill_rect(12, 56, 216, 86, st7789.CARD_BG)
    tft.rect(12, 56, 216, 86, st7789.RED if current_state == "TEMP_ALARM" else st7789.BLUE)
    tft.text_scaled("TEMP", 22, 64, st7789.GRAY, scale=2)
    tft.text(f"({sys_config['t_min']}~{sys_config['t_max']}C)", 100, 68, st7789.GRAY)
    temp_color = st7789.RED if current_state == "TEMP_ALARM" else st7789.ORANGE
    tft.text_scaled(f"{t} C", 44, 96, temp_color, scale=3)

    # 3. 湿度卡片
    tft.fill_rect(12, 154, 216, 86, st7789.CARD_BG)
    tft.rect(12, 154, 216, 86, st7789.RED if current_state == "HUM_ALARM" else st7789.CYAN)
    tft.text_scaled("HUMI", 22, 162, st7789.GRAY, scale=2)
    tft.text(f"({sys_config['h_min']}~{sys_config['h_max']}%)", 100, 166, st7789.GRAY)
    hum_color = st7789.RED if current_state == "HUM_ALARM" else st7789.CYAN
    tft.text_scaled(f"{h} %", 44, 194, hum_color, scale=3)

    # 4. 底部告警/网络状态卡片
    if current_state == "TEMP_ALARM":
        tft.fill_rect(12, 252, 216, 54, st7789.RED)
        tft.text_scaled("WARN: TEMP!", 32, 264, st7789.WHITE, scale=2)
        tft.text(f"IP: {ip}", 56, 290, st7789.WHITE)
    elif current_state == "HUM_ALARM":
        tft.fill_rect(12, 252, 216, 54, st7789.RED)
        tft.text_scaled("WARN: HUMI!", 32, 264, st7789.WHITE, scale=2)
        tft.text(f"IP: {ip}", 56, 290, st7789.WHITE)
    else:
        tft.fill_rect(12, 252, 216, 54, st7789.CARD_BG)
        tft.text_scaled("STATUS: OK", 40, 262, st7789.GREEN, scale=2)
        tft.text(f"IP: {ip}", 56, 288, st7789.GRAY)

    tft.show()


def load_config():
    global sys_config
    try:
        with open("config.json", "r") as f:
            sys_config.update(json.loads(f.read()))
            print("加载本地配置成功:", sys_config)
    except OSError:
        print("未找到本地配置，使用默认参数")


def save_config(new_cfg):
    global sys_config
    sys_config.update(new_cfg)
    try:
        with open("config.json", "w") as f:
            f.write(json.dumps(sys_config))
        print("配置已保存到 Flash:", sys_config)
    except Exception as e:
        print("保存配置失败:", e)


def mqtt_callback(topic, msg):
    print(f"收到指令: {topic} -> {msg}")
    try:
        if topic == b"testbox/config":
            new_cfg = json.loads(msg)
            save_config(new_cfg)
    except Exception as e:
        print("解析配置失败", e)


def sync_ntp_time():
    ntptime.host = "203.107.6.88"
    for i in range(5):
        try:
            ntptime.settime()
            return True
        except Exception:
            time.sleep(1)
    return False


# ==========================================
# 2. 网络连接与重连逻辑
# ==========================================
def connect_wifi():
    wlan = network.WLAN(network.STA_IF)
    wlan.active(True)
    if not wlan.isconnected():
        draw_boot_screen("Connecting...")
        wlan.connect(config.WIFI_SSID, config.WIFI_PASS)
        while not wlan.isconnected():
            time.sleep(0.5)
    ip = wlan.ifconfig()[0]
    return wlan, ip


def check_and_reconnect(mqtt_client, wlan):
    if not wlan.isconnected():
        try:
            wlan.connect(config.WIFI_SSID, config.WIFI_PASS)
            while not wlan.isconnected():
                time.sleep(0.5)
        except Exception:
            return False
    try:
        mqtt_client.connect()
        mqtt_client.subscribe(b"testbox/config")
        return True
    except Exception:
        return False


# ==========================================
# 3. 核心业务主循环
# ==========================================
def main():
    wlan, ip = connect_wifi()
    load_config()
    sync_ntp_time()

    # 开机亮蓝灯表示正在连接服务
    set_led_color(0, 0, 20)

    mqtt = MQTTClient(config.MQTT_CLIENT_ID, config.MQTT_BROKER)
    mqtt.set_callback(mqtt_callback)
    try:
        mqtt.connect()
        mqtt.subscribe(b"testbox/config")
        print("MQTT 连接成功并订阅配置话题！")
    except Exception as e:
        print("MQTT 连接失败:", e)

    last_report_time = 0
    last_alarm_state = "NORMAL"

    while True:
        try:
            mqtt.check_msg()

            dht_sensor.measure()
            t = dht_sensor.temperature()
            h = dht_sensor.humidity()

            # 判断当前报警状态
            current_state = "NORMAL"
            if t > sys_config.get("t_max", 30) or t < sys_config.get("t_min", 15):
                current_state = "TEMP_ALARM"
            elif h > sys_config.get("h_max", 80) or h < sys_config.get("h_min", 40):
                current_state = "HUM_ALARM"

            # ==============================
            # 根据状态改变 LED 颜色
            # ==============================
            if current_state != "NORMAL":
                set_led_color(50, 0, 0)  # 报警状态：红色 (亮度 50)
            else:
                set_led_color(0, 20, 0)  # 正常状态：微弱绿色指示灯运行正常

            t_now = time.localtime(time.time() + 8 * 3600)
            time_str = "{:02d}:{:02d}:{:02d}".format(t_now[3], t_now[4], t_now[5])

            # 刷新 ST7789 240x320 彩屏仪表盘
            draw_dashboard(time_str, t, h, current_state, ip)

            now = time.time()
            if (now - last_report_time >= 10) or (current_state != last_alarm_state):
                payload = json.dumps({"temperature": t, "humidity": h})
                mqtt.publish(b"testbox/data", payload.encode())
                print(f"[数据上报] 状态:{current_state} -> {payload}")

                last_report_time = now
                last_alarm_state = current_state

        except OSError:
            print("数据发送失败，触发重连...")
            set_led_color(20, 20, 0)  # 断网黄灯警告
            time.sleep(2)
            check_and_reconnect(mqtt, wlan)
        except Exception as e:
            print("循环异常:", e)

        time.sleep(1)


if __name__ == '__main__':
    main()
