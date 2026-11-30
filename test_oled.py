from machine import Pin, SPI
import time

# =========================================================
# 独立自检脚本（不依赖外部 st7789.py，防止旧模块缓存）
# 同时测试 SPI Mode 0 与 SPI Mode 3，用纯硬件比特流点亮屏幕
# =========================================================

dc = Pin(9, Pin.OUT, value=1)
rst = Pin(10, Pin.OUT, value=1)
cs = Pin(8, Pin.OUT, value=1)


def send_cmd(spi, cmd, data=None):
    cs.value(0)
    dc.value(0)
    spi.write(bytearray([cmd]))
    if data is not None:
        dc.value(1)
        spi.write(data)
    cs.value(1)


def test_screen(polarity, phase):
    print(f"正在测试 SPI polarity={polarity}, phase={phase} ...")
    spi = SPI(1, baudrate=10000000, polarity=polarity, phase=phase, sck=Pin(12), mosi=Pin(11))

    # 硬件复位
    rst.value(1)
    time.sleep_ms(50)
    rst.value(0)
    time.sleep_ms(50)
    rst.value(1)
    time.sleep_ms(150)

    send_cmd(spi, 0x01)           # SWRESET
    time.sleep_ms(150)
    send_cmd(spi, 0x11)           # SLPOUT
    time.sleep_ms(150)
    send_cmd(spi, 0x3A, b'\x55')  # 16-bit RGB565
    time.sleep_ms(10)
    send_cmd(spi, 0x36, b'\x00')  # MADCTL
    send_cmd(spi, 0x21)           # INVON
    send_cmd(spi, 0x13)           # NORON
    time.sleep_ms(10)
    send_cmd(spi, 0x29)           # DISPON
    time.sleep_ms(50)

    # 设置全屏窗口 240x320
    send_cmd(spi, 0x2A, b'\x00\x00\x00\xEF')
    send_cmd(spi, 0x2B, b'\x00\x00\x01\x3F')

    # 刷全屏红色 -> 绿色 -> 蓝色
    colors = [
        ("红色 RED", b'\xF8\x00'),
        ("绿色 GREEN", b'\x07\xE0'),
        ("蓝色 BLUE", b'\x00\x1F'),
    ]
    for name, color_bytes in colors:
        print(f"  -> 刷全屏: {name}")
        line = color_bytes * 240
        cs.value(0)
        dc.value(0)
        spi.write(b'\x2C')
        dc.value(1)
        for _ in range(320):
            spi.write(line)
        cs.value(1)
        time.sleep_ms(800)

    spi.deinit()


print("=== 开始屏幕硬件自检 ===")
# 先测试标准 Mode 0 (polarity=0, phase=0)
test_screen(0, 0)
# 再测试 ST7789 常用的 Mode 3 (polarity=1, phase=1)
test_screen(1, 1)
print("=== 自检完成！请观察屏幕是否闪过 红->绿->蓝 ===")
