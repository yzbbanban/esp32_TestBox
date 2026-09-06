import asyncio
import json
import websockets
from gmqtt import Client as MQTTClient

# 全局变量
connected_clients = set()
mqtt_client = None  # 提升为全局变量，方便在 WebSocket 接收时调用


# 1. 处理来自前端 WebSocket 的连接与消息接收
async def ws_handler(websocket):
    connected_clients.add(websocket)
    print(f"[WebSocket] 新的前端大屏已连接: {websocket.remote_address}")
    try:
        # 监听前端发来的消息
        async for message in websocket:
            print(f"[WebSocket 收到前端消息] {message}")
            try:
                data = json.loads(message)
                # 检查是否为下发配置的指令
                if data.get("action") == "set_config":
                    if mqtt_client:
                        # 重新打包阈值数据，去除不必要的 action 字段，发给 ESP32
                        config_payload = json.dumps({
                            "t_min": data.get("t_min"),
                            "t_max": data.get("t_max"),
                            "h_min": data.get("h_min"),
                            "h_max": data.get("h_max")
                        })
                        # 发布到控制话题
                        mqtt_client.publish('testbox/config', config_payload.encode(), qos=1)
                        print(f"[MQTT 下发指令成功] 话题: testbox/config | 内容: {config_payload}")
                    else:
                        print("[错误] MQTT 尚未连接，无法下发指令！")
            except Exception as parse_err:
                print("解析前端消息失败:", parse_err)

    except websockets.ConnectionClosed:
        pass
    finally:
        connected_clients.remove(websocket)
        print("[WebSocket] 前端大屏已断开连接")


# 2. 广播数据给所有网页大屏
async def broadcast_to_frontend(payload_str):
    if connected_clients:
        await asyncio.gather(*[client.send(payload_str) for client in connected_clients])


# 3. 接收到 ESP32 的 MQTT 消息时的回调
def on_message(client, topic, payload, qos, properties):
    try:
        message_str = payload.decode('utf-8')
        # 这里只打印数据上报话题，避免日志太乱
        if topic == 'testbox/data':
            print(f"[MQTT 收到数据] {message_str}")
            # 异步广播给网页
            asyncio.run_coroutine_threadsafe(broadcast_to_frontend(message_str), loop)
    except Exception as e:
        print("解析 MQTT 消息异常:", e)


def on_connect(client, flags, rc, properties):
    print("[MQTT] 成功连接到 Broker，开始订阅话题...")
    client.subscribe('testbox/data', qos=0)


# 4. 主异步入口
async def main():
    global loop, mqtt_client
    loop = asyncio.get_running_loop()

    # 初始化 MQTT 客户端
    mqtt_client = MQTTClient("mac_bridge_server")
    mqtt_client.on_connect = on_connect
    mqtt_client.on_message = on_message

    # 连接到本地运行的 MQTT Broker (或本机的 Mosquitto 服务)
    await mqtt_client.connect('127.0.0.1', port=1883)

    # 启动 WebSocket 服务
    async with websockets.serve(ws_handler, "0.0.0.0", 8765):
        print("[服务就绪] WebSocket 桥接服务已启动: ws://localhost:8765")
        await asyncio.Future()


if __name__ == '__main__':
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("服务已手动停止。")