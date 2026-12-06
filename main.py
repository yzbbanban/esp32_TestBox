import time
import network
import json
import socket
from machine import Pin, SPI
import dht
import st7789
import config
from umqtt.simple import MQTTClient
import ntptime
import neopixel

# ==========================================
# 1. 硬件引脚与全局配置
# ==========================================
DHT_PIN = 4
RELAY_PIN = 5
RGB_PIN = 48

# 采样与重连周期（毫秒）
DHT_INTERVAL_MS = 2000          # DHT11 规范要求至少 2 秒采样一次
REPORT_INTERVAL_MS = 5000       # MQTT 定时上报周期 (兼作设备在线心跳)
WIFI_RETRY_MS = 15000           # 离线后台重试 Wi-Fi 周期
MQTT_RETRY_MS = 10000           # MQTT 断线重连周期
DISCOVER_PORT = 18830           # 局域网 UDP 自动发现电脑端 Broker 端口

# 继电器自动控制回差防抖参数
TEMP_HYST = 1                   # 温度回落至 t_max - 1℃ 以下才关闭
HUM_HYST = 3                    # 湿度回落至 h_max - 3% 以下才关闭

# 初始化传感器
dht_sensor = dht.DHT11(Pin(DHT_PIN))

# 初始化 ST7789 2.0 寸彩屏 (240x320 竖屏)
# SCL=12, SDA=11, RST=10, DC=9, CS=8, BL=3V3
spi = SPI(1, baudrate=20000000, polarity=0, phase=0, sck=Pin(12), mosi=Pin(11))
tft = st7789.ST7789(
    spi,
    dc=Pin(9, Pin.OUT),
    rst=Pin(10, Pin.OUT),
    cs=Pin(8, Pin.OUT),
    width=240,
    height=320,
    rotation=0,
)

# 初始化板载 RGB 彩灯
np = neopixel.NeoPixel(Pin(RGB_PIN), 1)

# 默认全局配置（持久化到 config.json）
sys_config = {
    "t_min": 15,
    "t_max": 30,
    "h_min": 40,
    "h_max": 80,
    "relay_mode": "AUTO",       # "AUTO" 或 "MANUAL"
    "relay_manual": False,      # 手动模式下的开关状态
    "broker_ip": config.MQTT_BROKER,  # 自动记忆最近一次连通的电脑 IP
}

# 运行时状态
relay_is_on = False
mqtt_connected = False
ntp_synced = False
need_immediate_report = False

# 屏幕趋势图历史缓冲（最多保留 52 个采样点）
MAX_POINTS = 52
temp_history = []
hum_history = []

# 局部刷新缓存键（避免无变化区域重复刷屏）
ui_cache = {
    "header": None,
    "cards": None,
    "chart_len": -1,
    "footer": None,
}


# ==========================================
# 2. 硬件底层控制：RGB 灯 & 继电器（防漏电高阻态方案）
# ==========================================
def set_led_color(r, g, b):
    """设置板载 RGB 灯颜色 (0-255)"""
    np[0] = (r, g, b)
    np.write()


def set_relay(on):
    """
    安全驱动 5V 低电平触发继电器：
    - 开启：GPIO 输出低电平 (OUT, 0) 吸合
    - 关闭：GPIO 切换为高阻态输入 (IN) 彻底斩断电流
    """
    global relay_is_on
    if on:
        Pin(RELAY_PIN, Pin.OUT, value=0)
        relay_is_on = True
    else:
        Pin(RELAY_PIN, Pin.IN)
        relay_is_on = False


def update_relay_logic(t, h):
    """根据当前模式（AUTO/MANUAL）与回差防抖策略更新继电器"""
    global relay_is_on
    prev = relay_is_on

    if sys_config.get("relay_mode", "AUTO") == "MANUAL":
        target = bool(sys_config.get("relay_manual", False))
        set_relay(target)
    else:
        if t is None or h is None:
            return False
        t_max = sys_config.get("t_max", 30)
        h_max = sys_config.get("h_max", 80)

        if not relay_is_on:
            if (t > t_max) or (h > h_max):
                set_relay(True)
        else:
            if (t <= t_max - TEMP_HYST) and (h <= h_max - HUM_HYST):
                set_relay(False)

    return relay_is_on != prev


# ==========================================
# 3. 本地 Flash 配置持久化
# ==========================================
def load_config():
    global sys_config
    try:
        with open("config.json", "r") as f:
            loaded = json.loads(f.read())
            for k in ("t_min", "t_max", "h_min", "h_max", "relay_mode", "relay_manual", "broker_ip"):
                if k in loaded and loaded[k] is not None:
                    sys_config[k] = loaded[k]
            print("加载本地配置成功:", sys_config)
    except OSError:
        print("未找到本地配置，使用默认参数")
    except Exception as e:
        print("读取配置异常:", e)


def save_config(new_cfg):
    global sys_config
    changed = False
    for k in ("t_min", "t_max", "h_min", "h_max", "relay_mode", "relay_manual", "broker_ip"):
        if k in new_cfg and new_cfg[k] is not None:
            if sys_config.get(k) != new_cfg[k]:
                sys_config[k] = new_cfg[k]
                changed = True
    if changed:
        try:
            with open("config.json", "w") as f:
                f.write(json.dumps(sys_config))
            print("配置已保存到 Flash:", sys_config)
        except Exception as e:
            print("保存配置失败:", e)
    return changed


# ==========================================
# 4. 240x320 彩屏仪表盘（局部无闪烁刷新 + 迷你趋势图）
# ==========================================
def draw_boot_screen(status_text, sub_text=""):
    tft.fill(st7789.DARK_BG)
    tft.fill_rect(0, 0, 240, 44, st7789.HEADER_BG)
    tft.hline(0, 44, 240, st7789.BLUE)
    tft.text_scaled("ESP32 TESTBOX", 16, 14, st7789.WHITE, scale=2)
    tft.text_scaled(status_text, 16, 130, st7789.CYAN, scale=2)
    if sub_text:
        tft.text(sub_text, 16, 164, st7789.GRAY)
    tft.show()


def init_dashboard_bg():
    """首次绘制底层背景并重置缓存"""
    tft.fill(st7789.DARK_BG)
    tft.show()
    for k in ui_cache:
        ui_cache[k] = None
    ui_cache["chart_len"] = -1


def render_header(time_str, wifi_ok, mqtt_ok, is_alarm):
    """区域 1 (y: 0..36): 顶部时钟 + Wi-Fi / MQTT 状态灯"""
    key = (time_str, wifi_ok, mqtt_ok, is_alarm)
    if ui_cache["header"] == key:
        return
    ui_cache["header"] = key

    bg = st7789.DARK_RED if is_alarm else st7789.HEADER_BG
    border = st7789.RED if is_alarm else st7789.BLUE
    tft.fill_rect(0, 0, 240, 35, bg)
    tft.hline(0, 35, 240, border)

    # 左侧时间 (16px 宽 x 8 字符 = 128px)
    tft.text_scaled(time_str, 10, 10, st7789.WHITE, scale=2)

    # 右侧 Wi-Fi 状态指示
    w_col = st7789.GREEN if wifi_ok else st7789.DARK_GRAY
    tft.fill_circle(162, 18, 5, w_col)
    tft.text("W", 172, 14, st7789.WHITE if wifi_ok else st7789.GRAY)

    # 右侧 MQTT 状态指示
    m_col = st7789.CYAN if mqtt_ok else st7789.DARK_GRAY
    tft.fill_circle(202, 18, 5, m_col)
    tft.text("M", 212, 14, st7789.WHITE if mqtt_ok else st7789.GRAY)

    tft.show_region(0, 0, 240, 36)


def render_sensor_cards(t, h, state):
    """区域 2 (y: 42..136): 左右双大字温湿度卡片"""
    t_min = sys_config["t_min"]
    t_max = sys_config["t_max"]
    h_min = sys_config["h_min"]
    h_max = sys_config["h_max"]
    key = (t, h, state, t_min, t_max, h_min, h_max)
    if ui_cache["cards"] == key:
        return
    ui_cache["cards"] = key

    t_alarm = state in ("TEMP_HIGH", "TEMP_LOW", "BOTH_ALARM")
    h_alarm = state in ("HUM_HIGH", "HUM_LOW", "BOTH_ALARM")

    # 左侧温度卡片 (x=8, y=42, w=108, h=94)
    t_bg = st7789.DARK_RED if t_alarm else st7789.CARD_BG
    t_bd = st7789.RED if t_alarm else st7789.ORANGE
    tft.fill_rect(8, 42, 108, 94, t_bg)
    tft.rect(8, 42, 108, 94, t_bd)
    tft.text("TEMP", 16, 50, st7789.RED if t_alarm else st7789.ORANGE)
    t_str = "--C" if t is None else f"{t}C"
    t_x = 8 + max(4, (108 - len(t_str) * 24) // 2)
    tft.text_scaled(t_str, t_x, 72, st7789.WHITE if t_alarm else st7789.ORANGE, scale=3)
    tft.text(f"{t_min}~{t_max}C", 16, 118, st7789.GRAY)

    # 右侧湿度卡片 (x=124, y=42, w=108, h=94)
    h_bg = st7789.DARK_RED if h_alarm else st7789.CARD_BG
    h_bd = st7789.RED if h_alarm else st7789.CYAN
    tft.fill_rect(124, 42, 108, 94, h_bg)
    tft.rect(124, 42, 108, 94, h_bd)
    tft.text("HUMI", 132, 50, st7789.RED if h_alarm else st7789.CYAN)
    h_str = "--%" if h is None else f"{h}%"
    h_x = 124 + max(4, (108 - len(h_str) * 24) // 2)
    tft.text_scaled(h_str, h_x, 72, st7789.WHITE if h_alarm else st7789.CYAN, scale=3)
    tft.text(f"{h_min}~{h_max}%", 132, 118, st7789.GRAY)

    tft.show_region(0, 42, 240, 95)


def render_sparkline(chart_ver):
    """区域 3 (y: 144..250): 实时双曲线迷你趋势图"""
    if ui_cache["chart_len"] == chart_ver:
        return
    ui_cache["chart_len"] = chart_ver

    cx, cy, cw, ch = 8, 144, 224, 106
    tft.fill_rect(cx, cy, cw, ch, st7789.CARD_BG)
    tft.rect(cx, cy, cw, ch, st7789.GRID_LINE)

    # 图表标题与图例
    tft.text("TREND", 16, 151, st7789.GRAY)
    tft.fill_rect(144, 153, 8, 4, st7789.ORANGE)
    tft.text("T", 156, 151, st7789.ORANGE)
    tft.fill_rect(182, 153, 8, 4, st7789.CYAN)
    tft.text("H", 194, 151, st7789.CYAN)

    # 绘图区坐标
    px, py, pw, ph = 16, 166, 208, 76
    # 3 条辅助水平网格线
    for frac in (0, 1, 2, 3):
        gy = py + (ph * frac) // 3
        tft.hline(px, gy, pw, st7789.GRID_LINE)

    n = len(temp_history)
    if n >= 2:
        # 温度自适应量程（保证至少 10℃ 跨度避免噪点放大）
        t_lo = min(min(temp_history), sys_config["t_min"]) - 2
        t_hi = max(max(temp_history), sys_config["t_max"]) + 2
        if t_hi - t_lo < 10:
            t_hi = t_lo + 10

        # 湿度固定 0~100% 量程
        h_lo, h_hi = 0, 100

        step_x = pw / (MAX_POINTS - 1)
        start_x = px + pw - (n - 1) * step_x

        for i in range(n - 1):
            x0 = int(start_x + i * step_x)
            x1 = int(start_x + (i + 1) * step_x)

            # 湿度折线 (青色)
            hy0 = py + ph - int((hum_history[i] - h_lo) * ph / (h_hi - h_lo))
            hy1 = py + ph - int((hum_history[i + 1] - h_lo) * ph / (h_hi - h_lo))
            hy0 = max(py, min(py + ph, hy0))
            hy1 = max(py, min(py + ph, hy1))
            tft.line(x0, hy0, x1, hy1, st7789.CYAN)

            # 温度折线 (橙色，画 2px 粗度更醒目)
            ty0 = py + ph - int((temp_history[i] - t_lo) * ph / (t_hi - t_lo))
            ty1 = py + ph - int((temp_history[i + 1] - t_lo) * ph / (t_hi - t_lo))
            ty0 = max(py, min(py + ph, ty0))
            ty1 = max(py, min(py + ph, ty1))
            tft.line(x0, ty0, x1, ty1, st7789.ORANGE)
            if ty0 + 1 <= py + ph and ty1 + 1 <= py + ph:
                tft.line(x0, ty0 + 1, x1, ty1 + 1, st7789.ORANGE)
    else:
        tft.text("Collecting data...", 48, 200, st7789.DARK_GRAY)

    tft.show_region(0, 144, 240, 107)


def render_footer(state, r_on, r_mode, ip_str):
    """区域 4 (y: 258..314): 继电器状态 + 告警/IP 栏"""
    key = (state, r_on, r_mode, ip_str)
    if ui_cache["footer"] == key:
        return
    ui_cache["footer"] = key

    is_alarm = state != "NORMAL"
    fx, fy, fw, fh = 8, 258, 224, 56
    bg = st7789.DARK_RED if is_alarm else st7789.CARD_BG
    bd = st7789.RED if is_alarm else st7789.GRID_LINE
    tft.fill_rect(fx, fy, fw, fh, bg)
    tft.rect(fx, fy, fw, fh, bd)

    # 第一行：继电器状态胶囊
    dot_col = st7789.GREEN if r_on else st7789.DARK_GRAY
    tft.fill_circle(22, 273, 5, dot_col)
    mode_tag = "AUTO" if r_mode == "AUTO" else "MAN"
    r_txt = f"RELAY: {'ON ' if r_on else 'OFF'} [{mode_tag}]"
    tft.text(r_txt, 34, 269, st7789.GREEN if r_on else st7789.GRAY)

    # 第二行：告警文案或 IP 地址
    if state == "BOTH_ALARM":
        tft.text("WARN: TEMP & HUMI!", 18, 294, st7789.YELLOW)
    elif state == "TEMP_HIGH":
        tft.text("WARN: TEMP HIGH!", 18, 294, st7789.YELLOW)
    elif state == "TEMP_LOW":
        tft.text("WARN: TEMP LOW!", 18, 294, st7789.YELLOW)
    elif state == "HUM_HIGH":
        tft.text("WARN: HUMI HIGH!", 18, 294, st7789.YELLOW)
    elif state == "HUM_LOW":
        tft.text("WARN: HUMI LOW!", 18, 294, st7789.YELLOW)
    else:
        net_label = f"IP: {ip_str}" if ip_str else "OFFLINE MODE"
        tft.text(net_label, 18, 294, st7789.GRAY)

    tft.show_region(0, 258, 240, 57)


# ==========================================
# 5. 网络、NTP 与 MQTT 通信
# ==========================================
def sync_ntp_time():
    global ntp_synced
    ntptime.host = "203.107.6.88"
    for _ in range(3):
        try:
            ntptime.settime()
            ntp_synced = True
            print("NTP 对时成功")
            return True
        except Exception:
            time.sleep_ms(500)
    return False


def connect_wifi_with_timeout(wlan, timeout_s=8):
    """开机限时不阻塞联网：超时后直接进入本地离线监控"""
    wlan.active(True)
    if wlan.isconnected():
        return wlan.ifconfig()[0]

    draw_boot_screen("Connecting...", f"WiFi: {config.WIFI_SSID}")
    try:
        wlan.connect(config.WIFI_SSID, config.WIFI_PASS)
    except Exception as e:
        print("Wi-Fi 启动连接异常:", e)

    start = time.ticks_ms()
    while not wlan.isconnected():
        if time.ticks_diff(time.ticks_ms(), start) >= timeout_s * 1000:
            print("Wi-Fi 连接超时，进入离线本地监控模式")
            return ""
        time.sleep_ms(250)

    ip = wlan.ifconfig()[0]
    print("Wi-Fi 连接成功, IP:", ip)
    return ip


def mqtt_callback(topic, msg):
    global need_immediate_report
    print(f"[MQTT 指令] {topic} -> {msg}")
    try:
        if topic == b"testbox/config":
            new_cfg = json.loads(msg)
            if save_config(new_cfg):
                need_immediate_report = True
    except Exception as e:
        print("解析配置指令失败:", e)


def discover_broker_ip():
    """通过局域网 UDP 广播自动寻找电脑端 MQTT Broker 的可达 IP"""
    sock = None
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        except Exception:
            pass
        sock.settimeout(0.8)

        for attempt in range(3):
            try:
                sock.sendto(b"TESTBOX_DISCOVER", ("255.255.255.255", DISCOVER_PORT))
                data, addr = sock.recvfrom(64)
                if data and data.startswith(b"TESTBOX_BROKER:"):
                    found_ip = addr[0]
                    print(f"[自动发现] 找到局域网 Broker: {found_ip}")
                    return found_ip
            except OSError:
                pass
    except Exception as e:
        print("[自动发现] UDP 广播异常:", e)
    finally:
        if sock is not None:
            try:
                sock.close()
            except Exception:
                pass
    return None


def connect_mqtt(mqtt_client):
    global mqtt_connected
    try:
        mqtt_client.connect()
        mqtt_client.subscribe(b"testbox/config")
        mqtt_connected = True
        print(f"MQTT 连接成功 ({mqtt_client.server}) 并订阅 testbox/config")
        return True
    except Exception as e:
        mqtt_connected = False
        print(f"MQTT 直连失败 ({mqtt_client.server}:1883):", e)

    # 仅在局域网模式 (AUTO_DISCOVER=True) 下触发 UDP 广播寻找电脑 IP
    if not getattr(config, "AUTO_DISCOVER", True):
        return False

    # 直连失败时自动触发局域网 UDP 广播寻找新的电脑 IP
    found_ip = discover_broker_ip()
    if found_ip:
        mqtt_client.server = found_ip
        save_config({"broker_ip": found_ip})
        try:
            mqtt_client.connect()
            mqtt_client.subscribe(b"testbox/config")
            mqtt_connected = True
            print(f"MQTT 自动发现并连接成功 ({found_ip})!")
            return True
        except Exception as e2:
            mqtt_connected = False
            print(f"MQTT 连接发现的 IP 失败 ({found_ip}):", e2)
    return False


def eval_alarm_state(t, h):
    if t is None or h is None:
        return "NORMAL"
    t_high = t > sys_config["t_max"]
    t_low = t < sys_config["t_min"]
    h_high = h > sys_config["h_max"]
    h_low = h < sys_config["h_min"]

    t_bad = t_high or t_low
    h_bad = h_high or h_low
    if t_bad and h_bad:
        return "BOTH_ALARM"
    if t_high:
        return "TEMP_HIGH"
    if t_low:
        return "TEMP_LOW"
    if h_high:
        return "HUM_HIGH"
    if h_low:
        return "HUM_LOW"
    return "NORMAL"


def publish_telemetry(mqtt_client, t, h, state, ip_str):
    global mqtt_connected
    if not mqtt_connected or t is None or h is None:
        return False
    payload = json.dumps({
        "temperature": t,
        "humidity": h,
        "state": state,
        "relay_on": relay_is_on,
        "relay_mode": sys_config["relay_mode"],
        "relay_manual": sys_config["relay_manual"],
        "ip": ip_str,
        "config": {
            "t_min": sys_config["t_min"],
            "t_max": sys_config["t_max"],
            "h_min": sys_config["h_min"],
            "h_max": sys_config["h_max"],
        },
    })
    try:
        mqtt_client.publish(b"testbox/data", payload.encode())
        print(f"[上报] {payload}")
        return True
    except OSError as e:
        print("MQTT 上报断线:", e)
        mqtt_connected = False
        return False


# ==========================================
# 6. 主业务循环
# ==========================================
def main():
    global mqtt_connected, need_immediate_report

    # 上电默认断开继电器、亮蓝灯表示启动中
    set_relay(False)
    set_led_color(0, 0, 20)
    load_config()

    wlan = network.WLAN(network.STA_IF)
    ip_str = connect_wifi_with_timeout(wlan, timeout_s=8)

    if wlan.isconnected():
        draw_boot_screen("Syncing Time...", f"IP: {ip_str}")
        sync_ntp_time()

    # 若 config.py 关闭了局域网自动发现（云端部署模式），始终以 config.MQTT_BROKER 为准
    if getattr(config, "AUTO_DISCOVER", True):
        broker_ip = sys_config.get("broker_ip") or config.MQTT_BROKER
    else:
        broker_ip = config.MQTT_BROKER
    mqtt_port = getattr(config, "MQTT_PORT", 1883)
    mqtt_user = getattr(config, "MQTT_USER", None) or None
    mqtt_pass = getattr(config, "MQTT_PASS", None) or None
    mqtt = MQTTClient(
        config.MQTT_CLIENT_ID,
        broker_ip,
        port=mqtt_port,
        user=mqtt_user,
        password=mqtt_pass,
        keepalive=60,
    )
    mqtt.set_callback(mqtt_callback)
    if wlan.isconnected():
        connect_mqtt(mqtt)

    # 初始化暗黑仪表盘底图
    init_dashboard_bg()

    t_val, h_val = None, None
    current_state = "NORMAL"
    last_alarm_state = "NORMAL"
    chart_ver = 0

    last_dht_ms = time.ticks_add(time.ticks_ms(), -DHT_INTERVAL_MS)
    last_report_ms = 0
    last_wifi_retry_ms = time.ticks_ms()
    last_mqtt_retry_ms = time.ticks_ms()

    while True:
        now_ms = time.ticks_ms()

        # 1. 非阻塞检查 Wi-Fi 与 MQTT 状态，后台静默重连
        wifi_ok = wlan.isconnected()
        if wifi_ok:
            if not ip_str:
                ip_str = wlan.ifconfig()[0]
            if not ntp_synced:
                sync_ntp_time()
            if not mqtt_connected and time.ticks_diff(now_ms, last_mqtt_retry_ms) >= MQTT_RETRY_MS:
                last_mqtt_retry_ms = now_ms
                if connect_mqtt(mqtt):
                    need_immediate_report = True
        else:
            ip_str = ""
            mqtt_connected = False
            if time.ticks_diff(now_ms, last_wifi_retry_ms) >= WIFI_RETRY_MS:
                last_wifi_retry_ms = now_ms
                try:
                    wlan.connect(config.WIFI_SSID, config.WIFI_PASS)
                except Exception:
                    pass

        # 2. 接收 MQTT 下行控制指令（严格独立捕获 OSError）
        if mqtt_connected:
            try:
                mqtt.check_msg()
            except OSError as e:
                print("MQTT 心跳/接收断开:", e)
                mqtt_connected = False

        # 3. 定时 2 秒采集 DHT11（彻底隔离传感器偶发读取异常，绝不误判为断网）
        if time.ticks_diff(now_ms, last_dht_ms) >= DHT_INTERVAL_MS:
            last_dht_ms = now_ms
            try:
                dht_sensor.measure()
                t_val = dht_sensor.temperature()
                h_val = dht_sensor.humidity()

                temp_history.append(t_val)
                hum_history.append(h_val)
                if len(temp_history) > MAX_POINTS:
                    temp_history.pop(0)
                    hum_history.pop(0)
                chart_ver += 1
            except OSError as e:
                print("DHT11 偶发读取超时（已忽略）:", e)

        # 4. 评估告警状态与继电器闭环控制
        current_state = eval_alarm_state(t_val, h_val)
        relay_changed = update_relay_logic(t_val, h_val)
        if relay_changed:
            need_immediate_report = True

        # 5. 更新板载 RGB 状态指示灯
        if current_state != "NORMAL":
            set_led_color(45, 0, 0)       # 告警：红灯
        elif not wifi_ok:
            set_led_color(20, 15, 0)      # 离线本地模式：微黄灯
        else:
            set_led_color(0, 18, 0)       # 在线正常：微绿灯

        # 6. 局部无闪烁刷新 2.0 寸彩屏 4 大区域
        t_now = time.localtime(time.time() + 8 * 3600)
        time_str = "{:02d}:{:02d}:{:02d}".format(t_now[3], t_now[4], t_now[5])

        render_header(time_str, wifi_ok, mqtt_connected, current_state != "NORMAL")
        render_sensor_cards(t_val, h_val, current_state)
        render_sparkline(chart_ver)
        render_footer(current_state, relay_is_on, sys_config["relay_mode"], ip_str)

        # 7. MQTT 定时上报（或状态/配置变化时立即上报）
        due_report = time.ticks_diff(now_ms, last_report_ms) >= REPORT_INTERVAL_MS
        if mqtt_connected and t_val is not None and (
            due_report or need_immediate_report or current_state != last_alarm_state
        ):
            if publish_telemetry(mqtt, t_val, h_val, current_state, ip_str):
                last_report_ms = now_ms
                last_alarm_state = current_state
                need_immediate_report = False

        time.sleep_ms(200)


if __name__ == "__main__":
    main()
