import asyncio
import csv
import io
import json
import logging
import os
import sqlite3
import time
from datetime import datetime
from urllib.parse import parse_qs, urlparse
import urllib.request
import urllib.error

import websockets
from amqtt.broker import Broker
from gmqtt import Client as MQTTClient

# ==========================================
# 配置常量
# ==========================================
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, "testbox.db")

MQTT_HOST = "0.0.0.0"
MQTT_PORT = int(os.environ.get("MQTT_PORT", "1883"))
WS_PORT = int(os.environ.get("WS_PORT", "8765"))
HTTP_PORT = int(os.environ.get("HTTP_PORT", "8766"))
DISCOVER_PORT = 18830  # 局域网 UDP 自动发现端口

# 云端部署安全开关：
# - 设置 MQTT_USER 和 MQTT_PASS 环境变量即可强制开启 MQTT 账号密码鉴权
# - 设置 CLOUD_MODE=1 时，WS(8765) 和 HTTP(8766) 仅监听 127.0.0.1，完全交由宝塔 Nginx 反向代理
MQTT_USER = os.environ.get("MQTT_USER", "").strip()
MQTT_PASS = os.environ.get("MQTT_PASS", "").strip()
CLOUD_MODE = os.environ.get("CLOUD_MODE", "0") == "1"
INTERNAL_BIND_HOST = "127.0.0.1" if CLOUD_MODE else "0.0.0.0"

DEVICE_OFFLINE_TIMEOUT = 20  # 超过 20 秒未收到 ESP32 数据则判定离线


def build_broker_config():
    cfg = {
        "listeners": {
            "default": {
                "type": "tcp",
                "bind": f"{MQTT_HOST}:{MQTT_PORT}",
            }
        },
        "sys_interval": 10,
    }
    if MQTT_USER and MQTT_PASS:
        from pwdlib import PasswordHash
        from pwdlib.hashers.argon2 import Argon2Hasher

        passwd_path = os.path.join(BASE_DIR, ".mqtt_passwd")
        pwd_hash = PasswordHash((Argon2Hasher(),)).hash(MQTT_PASS)
        with open(passwd_path, "w", encoding="utf-8") as f:
            f.write(f"{MQTT_USER}:{pwd_hash}\n")
        cfg["plugins"] = {
            "amqtt.plugins.authentication.FileAuthPlugin": {
                "password_file": passwd_path,
            }
        }
    else:
        cfg["plugins"] = {
            "amqtt.plugins.authentication.AnonymousAuthPlugin": {
                "allow_anonymous": True,
            }
        }
    return cfg

ALARM_LABELS = {
    "TEMP_HIGH": "温度过高告警",
    "TEMP_LOW": "温度过低告警",
    "HUM_HIGH": "湿度过高告警",
    "HUM_LOW": "湿度过低告警",
    "BOTH_ALARM": "温湿度双重告警",
    "TEMP_ALARM": "温度异常告警",
    "HUM_ALARM": "湿度异常告警",
}


# ==========================================
# SQLite 数据持久化层
# ==========================================
class Storage:
    def __init__(self, db_path: str):
        self.conn = sqlite3.connect(db_path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self._init_tables()

    def _init_tables(self):
        cur = self.conn.cursor()
        cur.execute("""
            CREATE TABLE IF NOT EXISTS readings (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts INTEGER NOT NULL,
                temperature REAL NOT NULL,
                humidity REAL NOT NULL,
                state TEXT NOT NULL,
                relay_on INTEGER NOT NULL DEFAULT 0,
                relay_mode TEXT NOT NULL DEFAULT 'AUTO'
            )
        """)
        cur.execute("CREATE INDEX IF NOT EXISTS idx_readings_ts ON readings(ts)")

        cur.execute("""
            CREATE TABLE IF NOT EXISTS alarms (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts INTEGER NOT NULL,
                state TEXT NOT NULL,
                temperature REAL NOT NULL,
                humidity REAL NOT NULL,
                message TEXT NOT NULL
            )
        """)
        cur.execute("CREATE INDEX IF NOT EXISTS idx_alarms_ts ON alarms(ts)")

        cur.execute("""
            CREATE TABLE IF NOT EXISTS device_meta (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            )
        """)
        self.conn.commit()

    def add_reading(self, ts: int, temperature: float, humidity: float, state: str, relay_on: bool, relay_mode: str):
        self.conn.execute(
            "INSERT INTO readings (ts, temperature, humidity, state, relay_on, relay_mode) VALUES (?, ?, ?, ?, ?, ?)",
            (ts, temperature, humidity, state, 1 if relay_on else 0, relay_mode),
        )
        self.conn.commit()

    def add_alarm(self, ts: int, state: str, temperature: float, humidity: float, message: str):
        cur = self.conn.execute(
            "INSERT INTO alarms (ts, state, temperature, humidity, message) VALUES (?, ?, ?, ?, ?)",
            (ts, state, temperature, humidity, message),
        )
        self.conn.commit()
        return {
            "id": cur.lastrowid,
            "ts": ts,
            "state": state,
            "temperature": temperature,
            "humidity": humidity,
            "message": message,
        }

    def get_history(self, range_key: str = "1h", max_points: int = 240):
        now = int(time.time())
        if range_key == "realtime":
            rows = self.conn.execute(
                "SELECT ts, temperature, humidity, state, relay_on, relay_mode "
                "FROM readings ORDER BY ts DESC LIMIT 60"
            ).fetchall()
            rows = list(reversed(rows))
        else:
            seconds_map = {"1h": 3600, "24h": 86400, "7d": 7 * 86400}
            since = now - seconds_map.get(range_key, 3600)
            rows = self.conn.execute(
                "SELECT ts, temperature, humidity, state, relay_on, relay_mode "
                "FROM readings WHERE ts >= ? ORDER BY ts ASC",
                (since,),
            ).fetchall()

        items = [dict(r) for r in rows]
        # 超过 max_points 时均匀降采样，保证前端图表流畅
        if len(items) > max_points:
            step = len(items) / max_points
            sampled = [items[int(i * step)] for i in range(max_points - 1)]
            sampled.append(items[-1])
            items = sampled
        return items

    def get_all_for_export(self, range_key: str = "24h"):
        now = int(time.time())
        if range_key == "all":
            rows = self.conn.execute(
                "SELECT ts, temperature, humidity, state, relay_on, relay_mode FROM readings ORDER BY ts ASC"
            ).fetchall()
        else:
            seconds_map = {"1h": 3600, "24h": 86400, "7d": 7 * 86400}
            since = now - seconds_map.get(range_key, 86400)
            rows = self.conn.execute(
                "SELECT ts, temperature, humidity, state, relay_on, relay_mode "
                "FROM readings WHERE ts >= ? ORDER BY ts ASC",
                (since,),
            ).fetchall()
        return [dict(r) for r in rows]

    def get_alarms(self, limit: int = 30):
        rows = self.conn.execute(
            "SELECT id, ts, state, temperature, humidity, message FROM alarms ORDER BY ts DESC LIMIT ?",
            (limit,),
        ).fetchall()
        return [dict(r) for r in rows]

    def set_meta(self, key: str, value):
        self.conn.execute(
            "INSERT OR REPLACE INTO device_meta (key, value) VALUES (?, ?)",
            (key, json.dumps(value)),
        )
        self.conn.commit()

    def get_meta(self, key: str, default=None):
        row = self.conn.execute("SELECT value FROM device_meta WHERE key = ?", (key,)).fetchone()
        if not row:
            return default
        try:
            return json.loads(row["value"])
        except Exception:
            return default


# ==========================================
# 全局运行态
# ==========================================
storage = Storage(DB_PATH)
connected_clients = set()
mqtt_client = None
event_loop = None

state_store = {
    "device_online": False,
    "last_seen": 0,
    "latest": storage.get_meta("latest", None),
    "config": storage.get_meta(
        "config",
        {
            "t_min": 15,
            "t_max": 30,
            "h_min": 40,
            "h_max": 80,
            "relay_mode": "AUTO",
            "relay_manual": False,
        },
    ),
    "notify": storage.get_meta(
        "notify",
        {
            "enabled": True,
            "bark_url": "",
            "webhook_url": "",
            "cooldown_min": 10,
        },
    ),
    "last_alarm_state": "NORMAL",
    "last_alarm_ts": 0,
    "had_offline_alert": False,
    "notify_cooldowns": {},
}


# ==========================================
# 多通道手机告警推送 (Bark + 飞书/钉钉/企微 Webhook)
# ==========================================
def _http_post_json(url: str, payload: dict, timeout: float = 8.0):
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json; charset=utf-8"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.status, resp.read().decode("utf-8", errors="ignore")


def _send_notifications_sync(title: str, body: str, is_alarm: bool = True):
    cfg = state_store["notify"]
    bark_url = (cfg.get("bark_url") or "").strip()
    webhook_url = (cfg.get("webhook_url") or "").strip()

    if not bark_url and not webhook_url:
        return False, "未配置任何推送地址（请先填写 Bark 或 Webhook URL）"

    results = []
    any_ok = False

    if bark_url:
        try:
            # 自动兼容用户从 Bark App 直接复制的带示例标题/正文路径的链接
            # 例如 https://api.day.app/<key>/推送标题/推送内容 -> 自动提取为 https://api.day.app/<key>
            if not bark_url.startswith("http://") and not bark_url.startswith("https://"):
                target = f"https://api.day.app/{bark_url.strip('/')}"
            else:
                p = urlparse(bark_url)
                segs = [s for s in p.path.split("/") if s]
                if segs:
                    target = f"{p.scheme}://{p.netloc}/{segs[0]}"
                else:
                    target = bark_url.rstrip("/")

            bark_payload = {
                "title": title,
                "body": body,
                "group": "ESP32温控箱",
                "sound": "alarm" if is_alarm else "minuet",
                "level": "timeSensitive" if is_alarm else "active",
            }
            status, _ = _http_post_json(target, bark_payload)
            if 200 <= status < 300:
                any_ok = True
                results.append("Bark 推送成功")
            else:
                results.append(f"Bark 返回状态 {status}")
        except Exception as e:
            results.append(f"Bark 失败: {e}")

    if webhook_url:
        try:
            # 统一带上【ESP32温控箱】前缀，方便钉钉机器人直接配置关键词 "ESP32"
            text_content = f"【ESP32温控箱】{title}\n{body}"
            lower_url = webhook_url.lower()
            if "feishu.cn" in lower_url or "larksuite.com" in lower_url:
                wh_payload = {"msg_type": "text", "content": {"text": text_content}}
            elif "dingtalk.com" in lower_url:
                wh_payload = {"msgtype": "text", "text": {"content": text_content}}
            else:
                # 企业微信及通用文本 Webhook
                wh_payload = {"msgtype": "text", "text": {"content": text_content}}

            status, resp_text = _http_post_json(webhook_url, wh_payload)
            if 200 <= status < 300:
                # 钉钉/企微即使关键词不匹配也会返回 HTTP 200，需校验 JSON 里的 errcode
                err_msg = ""
                try:
                    resp_json = json.loads(resp_text)
                    if resp_json.get("errcode", 0) != 0:
                        err_msg = resp_json.get("errmsg", str(resp_json))
                except Exception:
                    pass
                if err_msg:
                    results.append(f"Webhook 被拒: {err_msg}")
                else:
                    any_ok = True
                    results.append("Webhook 推送成功")
            else:
                results.append(f"Webhook 返回状态 {status}")
        except Exception as e:
            results.append(f"Webhook 失败: {e}")

    return any_ok, "；".join(results)


async def trigger_push(event_key: str, title: str, body: str, is_alarm: bool = True, bypass_cooldown: bool = False):
    cfg = state_store["notify"]
    if not bypass_cooldown:
        if not cfg.get("enabled", True):
            return
        if not (cfg.get("bark_url") or "").strip() and not (cfg.get("webhook_url") or "").strip():
            return
        cooldown_sec = max(1, int(cfg.get("cooldown_min", 10))) * 60
        last_ts = state_store["notify_cooldowns"].get(event_key, 0)
        now = time.time()
        if is_alarm and (now - last_ts < cooldown_sec):
            return
        state_store["notify_cooldowns"][event_key] = now

    ok, detail = await asyncio.to_thread(_send_notifications_sync, title, body, is_alarm)
    print(f"[手机推送] {title} -> {'成功' if ok else '失败'} ({detail})")
    return ok, detail


# ==========================================
# 局域网 UDP 自动发现响应协议 (端口 18830)
# ==========================================
class DiscoveryProtocol(asyncio.DatagramProtocol):
    def connection_made(self, transport):
        self.transport = transport

    def datagram_received(self, data, addr):
        if data.strip() == b"TESTBOX_DISCOVER":
            reply = f"TESTBOX_BROKER:{MQTT_PORT}".encode("utf-8")
            self.transport.sendto(reply, addr)
            print(f"[自动发现] 收到 ESP32({addr[0]}) 广播查询，已回复可达 Broker 端口 {MQTT_PORT}")


async def broadcast_json(obj: dict):
    if not connected_clients:
        return
    payload = json.dumps(obj, ensure_ascii=False)
    dead = []
    for client in list(connected_clients):
        try:
            await client.send(payload)
        except Exception:
            dead.append(client)
    for client in dead:
        connected_clients.discard(client)


# ==========================================
# WebSocket 服务 (端口 8765)
# ==========================================
async def ws_handler(websocket):
    connected_clients.add(websocket)
    print(f"[WebSocket] 前端大屏已连接: {websocket.remote_address}")

    try:
        # 连接成功后立即同步最新状态、配置、历史曲线与告警日志
        init_payload = {
            "type": "init",
            "device_online": state_store["device_online"],
            "last_seen": state_store["last_seen"],
            "latest": state_store["latest"],
            "config": state_store["config"],
            "notify": state_store["notify"],
            "history": storage.get_history("realtime"),
            "alarms": storage.get_alarms(30),
        }
        await websocket.send(json.dumps(init_payload, ensure_ascii=False))

        async for message in websocket:
            print(f"[WebSocket 指令] {message}")
            try:
                data = json.loads(message)
                action = data.get("action")

                if action == "set_config":
                    cfg_patch = {
                        "t_min": float(data["t_min"]),
                        "t_max": float(data["t_max"]),
                        "h_min": float(data["h_min"]),
                        "h_max": float(data["h_max"]),
                    }
                    state_store["config"].update(cfg_patch)
                    storage.set_meta("config", state_store["config"])
                    if mqtt_client:
                        mqtt_client.publish("testbox/config", json.dumps(cfg_patch).encode(), qos=1)
                    await broadcast_json({"type": "config_updated", "config": state_store["config"]})

                elif action == "set_relay":
                    relay_patch = {
                        "relay_mode": data.get("relay_mode", "AUTO"),
                        "relay_manual": bool(data.get("relay_manual", False)),
                    }
                    state_store["config"].update(relay_patch)
                    storage.set_meta("config", state_store["config"])
                    if mqtt_client:
                        mqtt_client.publish("testbox/config", json.dumps(relay_patch).encode(), qos=1)
                    await broadcast_json({"type": "config_updated", "config": state_store["config"]})

                elif action == "set_notify":
                    notify_cfg = {
                        "enabled": bool(data.get("enabled", True)),
                        "bark_url": str(data.get("bark_url", "")).strip(),
                        "webhook_url": str(data.get("webhook_url", "")).strip(),
                        "cooldown_min": max(1, int(data.get("cooldown_min", 10))),
                    }
                    state_store["notify"] = notify_cfg
                    storage.set_meta("notify", notify_cfg)
                    await broadcast_json({"type": "notify_updated", "notify": notify_cfg})

                elif action == "test_notify":
                    ok, detail = await trigger_push(
                        "TEST",
                        "🔔 ESP32 温控箱测试通知",
                        f"推送通道配置正常！当前时间：{datetime.now().strftime('%H:%M:%S')}",
                        is_alarm=False,
                        bypass_cooldown=True,
                    )
                    await websocket.send(
                        json.dumps({"type": "notify_test_result", "ok": ok, "detail": detail}, ensure_ascii=False)
                    )

            except Exception as err:
                print("[WebSocket 解析异常]", err)
    except websockets.ConnectionClosed as e:
        print(f"[WebSocket] 前端大屏已断开 (code={e.code}, reason={e.reason})")
    except Exception as e:
        print(f"[WebSocket] 处理异常: {type(e).__name__}: {e}")
    finally:
        connected_clients.discard(websocket)


# ==========================================
# 轻量异步 HTTP API (端口 8766，历史查询与 CSV 导出)
# ==========================================
async def http_handler(reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
    try:
        request_line = await asyncio.wait_for(reader.readline(), timeout=5.0)
        if not request_line:
            return
        parts = request_line.decode("utf-8", errors="ignore").strip().split(" ")
        if len(parts) < 2:
            return
        method, raw_path = parts[0], parts[1]

        # 读完剩余 HTTP 头
        while True:
            line = await reader.readline()
            if not line or line == b"\r\n":
                break

        parsed = urlparse(raw_path)
        path = parsed.path
        qs = parse_qs(parsed.query)

        if method == "OPTIONS":
            resp = (
                "HTTP/1.1 204 No Content\r\n"
                "Access-Control-Allow-Origin: *\r\n"
                "Access-Control-Allow-Methods: GET, OPTIONS\r\n"
                "Access-Control-Allow-Headers: Content-Type\r\n"
                "Connection: close\r\n\r\n"
            ).encode("utf-8")
            writer.write(resp)
            await writer.drain()
            return

        if path == "/api/history":
            range_key = qs.get("range", ["1h"])[0]
            items = storage.get_history(range_key)
            body = json.dumps({"range": range_key, "items": items}, ensure_ascii=False).encode("utf-8")
            headers = (
                "HTTP/1.1 200 OK\r\n"
                "Content-Type: application/json; charset=utf-8\r\n"
                "Access-Control-Allow-Origin: *\r\n"
                f"Content-Length: {len(body)}\r\n"
                "Connection: close\r\n\r\n"
            ).encode("utf-8")
            writer.write(headers + body)

        elif path == "/api/alarms":
            limit = int(qs.get("limit", ["30"])[0])
            items = storage.get_alarms(min(limit, 200))
            body = json.dumps({"items": items}, ensure_ascii=False).encode("utf-8")
            headers = (
                "HTTP/1.1 200 OK\r\n"
                "Content-Type: application/json; charset=utf-8\r\n"
                "Access-Control-Allow-Origin: *\r\n"
                f"Content-Length: {len(body)}\r\n"
                "Connection: close\r\n\r\n"
            ).encode("utf-8")
            writer.write(headers + body)

        elif path == "/api/export.csv":
            range_key = qs.get("range", ["24h"])[0]
            rows = storage.get_all_for_export(range_key)
            buf = io.StringIO()
            writer_csv = csv.writer(buf)
            writer_csv.writerow(["时间", "温度(℃)", "湿度(%)", "系统状态", "继电器状态", "控制模式"])
            for r in rows:
                t_str = datetime.fromtimestamp(r["ts"]).strftime("%Y-%m-%d %H:%M:%S")
                writer_csv.writerow([
                    t_str,
                    r["temperature"],
                    r["humidity"],
                    r["state"],
                    "ON" if r["relay_on"] else "OFF",
                    r["relay_mode"],
                ])
            body = buf.getvalue().encode("utf-8-sig")
            filename = f"esp32_testbox_{range_key}.csv"
            headers = (
                "HTTP/1.1 200 OK\r\n"
                "Content-Type: text/csv; charset=utf-8\r\n"
                f'Content-Disposition: attachment; filename="{filename}"\r\n'
                "Access-Control-Allow-Origin: *\r\n"
                f"Content-Length: {len(body)}\r\n"
                "Connection: close\r\n\r\n"
            ).encode("utf-8")
            writer.write(headers + body)

        else:
            body = b'{"error":"not found"}'
            headers = (
                "HTTP/1.1 404 Not Found\r\n"
                "Content-Type: application/json\r\n"
                "Access-Control-Allow-Origin: *\r\n"
                f"Content-Length: {len(body)}\r\n"
                "Connection: close\r\n\r\n"
            ).encode("utf-8")
            writer.write(headers + body)

        await writer.drain()
    except Exception as e:
        print("[HTTP 异常]", e)
    finally:
        try:
            writer.close()
            await writer.wait_closed()
        except Exception:
            pass


# ==========================================
# MQTT 回调与心跳监控
# ==========================================
def on_mqtt_connect(client, flags, rc, properties):
    print("[MQTT Bridge] 已连接内置 Broker，订阅 testbox/data")
    client.subscribe("testbox/data", qos=0)


def on_mqtt_message(client, topic, payload, qos, properties):
    if topic != "testbox/data":
        return
    try:
        raw = json.loads(payload.decode("utf-8"))
        now_ts = int(time.time())
        temp = float(raw["temperature"])
        hum = float(raw["humidity"])
        state = raw.get("state", "NORMAL")
        relay_on = bool(raw.get("relay_on", False))
        relay_mode = raw.get("relay_mode", state_store["config"].get("relay_mode", "AUTO"))
        relay_manual = bool(raw.get("relay_manual", state_store["config"].get("relay_manual", False)))
        ip_addr = raw.get("ip", "")

        # 双向同步设备实际配置
        if isinstance(raw.get("config"), dict):
            for k in ("t_min", "t_max", "h_min", "h_max"):
                if k in raw["config"]:
                    state_store["config"][k] = raw["config"][k]
        state_store["config"]["relay_mode"] = relay_mode
        state_store["config"]["relay_manual"] = relay_manual
        storage.set_meta("config", state_store["config"])

        # 写入 SQLite 历史表
        storage.add_reading(now_ts, temp, hum, state, relay_on, relay_mode)

        # 告警事件去重落库与手机推送（含恢复正常通知）
        prev_state = state_store["last_alarm_state"]
        alarm_event = None
        if state != "NORMAL":
            label = ALARM_LABELS.get(state, f"环境异常({state})")
            relay_desc = "已开启" if relay_on else "已关闭"
            msg = f"{label}：温度 {temp}℃，湿度 {hum}%"
            if state != prev_state or (now_ts - state_store["last_alarm_ts"] >= 60):
                alarm_event = storage.add_alarm(now_ts, state, temp, hum, msg)
                state_store["last_alarm_ts"] = now_ts
            asyncio.run_coroutine_threadsafe(
                trigger_push(
                    f"ALARM:{state}",
                    f"⚠️ {label}",
                    f"温度 {temp}℃ | 湿度 {hum}% | 继电器{relay_desc} ({relay_mode})",
                    is_alarm=True,
                ),
                event_loop,
            )
        elif prev_state != "NORMAL":
            # 从异常恢复为正常：清除告警冷却并立即发送恢复通知
            state_store["notify_cooldowns"].pop(f"ALARM:{prev_state}", None)
            asyncio.run_coroutine_threadsafe(
                trigger_push(
                    "RECOVERY",
                    "✅ 环境指标已恢复正常",
                    f"当前温度 {temp}℃，湿度 {hum}%",
                    is_alarm=False,
                ),
                event_loop,
            )
        state_store["last_alarm_state"] = state

        # 检测设备从离线恢复上线
        was_offline_alerted = state_store["had_offline_alert"]
        if was_offline_alerted:
            state_store["had_offline_alert"] = False
            asyncio.run_coroutine_threadsafe(
                trigger_push(
                    "ONLINE",
                    "🟢 ESP32 设备已重新上线",
                    f"IP: {ip_addr or '未知'} | 温度 {temp}℃ | 湿度 {hum}%",
                    is_alarm=False,
                ),
                event_loop,
            )

        telemetry = {
            "ts": now_ts,
            "temperature": temp,
            "humidity": hum,
            "state": state,
            "relay_on": relay_on,
            "relay_mode": relay_mode,
            "relay_manual": relay_manual,
            "ip": ip_addr,
        }
        state_store["latest"] = telemetry
        state_store["device_online"] = True
        state_store["last_seen"] = now_ts
        storage.set_meta("latest", telemetry)

        print(f"[数据] T={temp}℃ H={hum}% 状态={state} 继电器={'ON' if relay_on else 'OFF'}({relay_mode})")

        asyncio.run_coroutine_threadsafe(
            broadcast_json({
                "type": "telemetry",
                "device_online": True,
                "last_seen": now_ts,
                "data": telemetry,
                "config": state_store["config"],
                "alarm_event": alarm_event,
            }),
            event_loop,
        )
    except Exception as e:
        print("[MQTT 数据解析异常]", e)


async def heartbeat_watchdog():
    """定时检查 ESP32 是否超时离线"""
    while True:
        await asyncio.sleep(5)
        if state_store["device_online"]:
            elapsed = time.time() - state_store["last_seen"]
            if elapsed > DEVICE_OFFLINE_TIMEOUT:
                state_store["device_online"] = False
                state_store["had_offline_alert"] = True
                print(f"[心跳告警] ESP32 已超过 {DEVICE_OFFLINE_TIMEOUT}s 无响应，标记为离线")
                await broadcast_json({
                    "type": "status",
                    "device_online": False,
                    "last_seen": state_store["last_seen"],
                })
                last_str = datetime.fromtimestamp(state_store["last_seen"]).strftime("%H:%M:%S")
                await trigger_push(
                    "OFFLINE",
                    "📡 ESP32 设备已离线",
                    f"已超过 {DEVICE_OFFLINE_TIMEOUT} 秒未收到心跳（最后上报：{last_str}），请检查供电或 Wi-Fi",
                    is_alarm=True,
                )


# ==========================================
# 单进程统一启动入口
# ==========================================
async def main():
    global event_loop, mqtt_client
    event_loop = asyncio.get_running_loop()

    # 1. 启动内置 MQTT Broker (1883)
    broker_cfg = build_broker_config()
    broker = Broker(broker_cfg)
    await broker.start()
    auth_mode = f"已开启密码鉴权 (用户: {MQTT_USER})" if (MQTT_USER and MQTT_PASS) else "匿名模式 (本地开发)"
    print(f"🚀 内置 MQTT Broker 已启动: mqtt://0.0.0.0:{MQTT_PORT} [{auth_mode}]")

    # 2. 启动内部 MQTT Bridge 客户端（强制使用 MQTT 3.1.1 / version=4 兼容 amqtt）
    mqtt_client = MQTTClient("esp32_testbox_unified_server")
    if MQTT_USER and MQTT_PASS:
        mqtt_client.set_auth_credentials(MQTT_USER, MQTT_PASS)
    mqtt_client.on_connect = on_mqtt_connect
    mqtt_client.on_message = on_mqtt_message
    await mqtt_client.connect("127.0.0.1", port=MQTT_PORT, version=4)

    # 3. 局域网模式下启动 UDP 自动发现服务 (18830)
    if not CLOUD_MODE:
        await event_loop.create_datagram_endpoint(
            lambda: DiscoveryProtocol(),
            local_addr=("0.0.0.0", DISCOVER_PORT),
        )
        print(f"📡 局域网免配自动发现服务已启动: udp://0.0.0.0:{DISCOVER_PORT}")

    # 4. 启动轻量 HTTP 历史/导出服务 (8766)
    http_server = await asyncio.start_server(http_handler, INTERNAL_BIND_HOST, HTTP_PORT)
    print(f"📊 历史数据 & CSV 导出接口已启动: http://{INTERNAL_BIND_HOST}:{HTTP_PORT}")

    # 5. 启动设备心跳监控协程
    asyncio.create_task(heartbeat_watchdog())

    # 6. 启动 WebSocket 实时推送服务 (8765)
    # 关闭 permessage-deflate 压缩并放宽心跳超时，避免浏览器/代理兼容导致反复断开
    async with websockets.serve(
        ws_handler,
        INTERNAL_BIND_HOST,
        WS_PORT,
        compression=None,
        ping_interval=30,
        ping_timeout=30,
    ):
        print(f"🌐 WebSocket 实时大屏服务已启动: ws://{INTERNAL_BIND_HOST}:{WS_PORT}")
        print(f"💾 SQLite 数据库路径: {DB_PATH}")
        await asyncio.Future()


if __name__ == "__main__":
    logging.basicConfig(level=logging.WARNING, format="[%(asctime)s] %(levelname)s: %(message)s")
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\n服务已安全停止。")
