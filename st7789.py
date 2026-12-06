import time
import framebuf


class ST7789(framebuf.FrameBuffer):
    """
    ST7789 240x320 RGB565 彩屏 MicroPython 纯 Python 驱动
    基于内置 framebuf，支持全屏/局部无闪烁刷新、放大字号文本与基础矢量绘图
    """

    def __init__(self, spi, dc, rst, cs=None, width=240, height=320, rotation=0, invert=True):
        self.spi = spi
        self.dc = dc
        self.rst = rst
        self.cs = cs
        self.width = width
        self.height = height
        self.rotation = rotation % 4
        self.invert = invert

        self.dc.init(self.dc.OUT, value=1)
        if self.rst is not None:
            self.rst.init(self.rst.OUT, value=1)
        if self.cs is not None:
            self.cs.init(self.cs.OUT, value=1)

        # 240x320x2 = 153,600 Bytes (ESP32-S3 拥有充足内存支持全屏缓冲)
        self.buf = bytearray(self.width * self.height * 2)
        super().__init__(self.buf, self.width, self.height, framebuf.RGB565)

        # 用于放大字体的临时单字符缓冲区 (8x8)
        self._char_buf = bytearray(8 * 8 * 2)
        self._char_fb = framebuf.FrameBuffer(self._char_buf, 8, 8, framebuf.RGB565)

        self.init_display()

    def _write(self, cmd=None, data=None):
        """标准 ST7789 SPI 事务：在同一 CS 周期内完成命令及紧随的数据写入"""
        if self.cs is not None:
            self.cs.value(0)
        if cmd is not None:
            self.dc.value(0)
            self.spi.write(bytearray([cmd]))
        if data is not None:
            self.dc.value(1)
            self.spi.write(data)
        if self.cs is not None:
            self.cs.value(1)

    def _write_cmd(self, cmd):
        self._write(cmd=cmd)

    def _write_data(self, data):
        self._write(data=data)

    def reset(self):
        if self.rst is not None:
            self.rst.value(1)
            time.sleep_ms(50)
            self.rst.value(0)
            time.sleep_ms(50)
            self.rst.value(1)
            time.sleep_ms(150)

    def init_display(self):
        self.reset()

        self._write(0x01)  # SWRESET 软复位
        time.sleep_ms(150)

        self._write(0x11)  # SLPOUT 退出休眠
        time.sleep_ms(120)

        self._write(0x3A, b'\x55')  # COLMOD 像素格式: 16-bit RGB565
        time.sleep_ms(10)

        # MADCTL 屏幕旋转方向控制
        # 0: 竖屏 (240x320), 1: 横屏 (320x240), 2: 倒竖屏, 3: 倒横屏
        madctl_map = (0x00, 0x60, 0xC0, 0xA0)
        self._write(0x36, bytearray([madctl_map[self.rotation]]))

        # IPS 屏幕默认需要开启反色 (INVON 0x21) 颜色才正常；若颜色反了可传 invert=False
        self._write(0x21 if self.invert else 0x20)
        time.sleep_ms(10)

        self._write(0x13)  # NORON 正常显示模式
        time.sleep_ms(10)

        self._write(0x29)  # DISPON 开启显示
        time.sleep_ms(50)

    def set_window(self, x0, y0, x1, y1):
        self._write(0x2A, bytearray([x0 >> 8, x0 & 0xFF, x1 >> 8, x1 & 0xFF]))  # CASET
        self._write(0x2B, bytearray([y0 >> 8, y0 & 0xFF, y1 >> 8, y1 & 0xFF]))  # RASET

    def show(self):
        """将全屏显存分块刷新到屏幕"""
        self.show_region(0, 0, self.width, self.height)

    def show_region(self, x, y, w, h):
        """
        局部区域刷新（仅向屏幕发送变化区域的显存，消除整屏闪烁并提速）
        """
        if x < 0:
            w += x
            x = 0
        if y < 0:
            h += y
            y = 0
        if x + w > self.width:
            w = self.width - x
        if y + h > self.height:
            h = self.height - y
        if w <= 0 or h <= 0:
            return

        self.set_window(x, y, x + w - 1, y + h - 1)
        if self.cs is not None:
            self.cs.value(0)
        self.dc.value(0)
        self.spi.write(b'\x2c')  # RAMWR
        self.dc.value(1)

        mv = memoryview(self.buf)
        row_bytes = self.width * 2

        if x == 0 and w == self.width:
            # 整行连续内存，直接按 16KB 分块高速发送
            start = y * row_bytes
            end = (y + h) * row_bytes
            chunk_size = 16384
            for i in range(start, end, chunk_size):
                self.spi.write(mv[i:min(i + chunk_size, end)])
        else:
            # 非整宽区域按行切片发送
            x_offset = x * 2
            span = w * 2
            for row in range(y, y + h):
                base = row * row_bytes + x_offset
                self.spi.write(mv[base:base + span])

        if self.cs is not None:
            self.cs.value(1)

    def fill_circle(self, x0, y0, r, color):
        """绘制实心圆（用于状态指示灯）"""
        for dy in range(-r, r + 1):
            dx = int((r * r - dy * dy) ** 0.5)
            self.hline(x0 - dx, y0 + dy, dx * 2 + 1, color)

    def text_scaled(self, s, x, y, color, bg=None, scale=2):
        """
        绘制放大倍数的 ASCII 文本 (解决原 8x8 字体在高分屏上过小的问题)
        scale=2 -> 16x16 像素/字; scale=3 -> 24x24 像素/字; scale=4 -> 32x32 像素/字
        """
        if scale <= 1:
            if bg is not None:
                self.fill_rect(x, y, len(s) * 8, 8, bg)
            self.text(s, x, y, color)
            return

        cx = x
        for ch in s:
            if bg is not None:
                self.fill_rect(cx, y, 8 * scale, 8 * scale, bg)
            self._char_fb.fill(0)
            self._char_fb.text(ch, 0, 0, 0xFFFF)
            for py in range(8):
                for px in range(8):
                    if self._char_fb.pixel(px, py):
                        self.fill_rect(cx + px * scale, y + py * scale, scale, scale, color)
            cx += 8 * scale


def color565(r, g, b):
    """
    将 (R, G, B) 转换为 framebuf.RGB565 使用的小端序 16-bit 颜色值
    """
    c = ((r & 0xF8) << 8) | ((g & 0xFC) << 3) | (b >> 3)
    return ((c & 0xFF) << 8) | (c >> 8)


# 常用颜色常量 (深蓝暗黑 IoT 科技风配色)
BLACK       = color565(0, 0, 0)
WHITE       = color565(245, 248, 255)
RED         = color565(255, 72, 88)
DARK_RED    = color565(92, 22, 32)
GREEN       = color565(46, 213, 115)
DARK_GREEN  = color565(18, 72, 46)
BLUE        = color565(46, 134, 255)
CYAN        = color565(0, 210, 225)
YELLOW      = color565(255, 200, 45)
ORANGE      = color565(255, 148, 52)
GRAY        = color565(140, 156, 180)
DARK_GRAY   = color565(64, 78, 102)
DARK_BG     = color565(11, 18, 32)
CARD_BG     = color565(22, 32, 52)
HEADER_BG   = color565(18, 42, 78)
GRID_LINE   = color565(38, 52, 78)
