import sys
import cv2
import os
import subprocess
import time
import ctypes
from ctypes import wintypes

# 传统conhost控制台主机需要开启虚拟终端，以支持ANSI转义序列，继而可将光标移动至左上角（替换清屏操作，消除屏幕闪烁）
def enable_virtual_terminal():
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        # Windows固定魔法数字：代表标准输出（控制台输出）
        std_output_handle = -11
        # 控制台输出的句柄
        h_stdout = kernel32.GetStdHandle(std_output_handle)
        # 控制台模式位标记，用以开启虚拟终端（VT）处理
        enable_virtual_terminal_processing = 0x0004
        # 读取控制台当前（原有）模式，不能直接覆盖，需要在原有基础上追加功能
        mode = wintypes.DWORD()
        kernel32.GetConsoleMode(h_stdout, ctypes.byref(mode))
        # 按位或，保留原有全部设置，只额外打开VT功能，不影响控制台其他行为
        kernel32.SetConsoleMode(h_stdout, mode.value | enable_virtual_terminal_processing)
    except (ctypes.WinError, OSError):
        pass

# ========== 固定常量 ==========
TARGET_PIX_W = 1920
TARGET_PIX_H = 1080
TARGET_FPS = 20
# 控制台一行字符数量
CONSOLE_CHAR_COLS = 209  # 140 → 240 → 192 → 216 → 208 → 210 → 209
# ASCII灰度字符表，从暗到亮；字体宽高比
CHAR_TABLE = " .'`^\",:;Il!i<>~_?-}{][)(|/tfjrxnuvcXYUJQL0OZompwqdhkbao*#MW&8%B@$"
FONT_ASPECT_RATIO = 2.15  # 2.3 → 2.15
# 全局变量：用于标记是否收到退出信号（适配传统conhost控制台主机）
g_need_exit = False

# 设置控制台窗口最大化，并注册控制台关闭回调
def maximize_console_window():
    try:
        # 加载Windows系统两个底层dll库
        # kernel32：控制台相关API；user32：窗口界面相关API
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        # WINFUNCTYPE：定义Windows回调函数的函数签名（类型模板）
        # 返回值：BOOL布尔；入参：DWORD无符号整数
        phandler_routine = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.DWORD)

        # Windows会在控制台发生事件时调用这个回调处理函数
        def _console_ctrl_handler(dw_ctrl_type):
            global g_need_exit
            # dw_ctrl_type == 2 代表 CTRL_CLOSE_EVENT：用户点窗口右上角X关闭
            if dw_ctrl_type == 2:
                g_need_exit = True
            return 0

        # SetConsoleCtrlHandler：把上面的回调函数注册给Windows控制台
        # 第二个参数True=添加这个处理器；# type:ignore 屏蔽类型检查告警
        kernel32.SetConsoleCtrlHandler(phandler_routine(_console_ctrl_handler), True)  # type: ignore

        # 保存原始控制台标题：创建一块256字符的unicode缓冲区，对应下面的W（Wide-String宽字符版本）
        # 生成临时窗口标题（需要使用“字节序列转字符串”的方法，规则即字符编码），修改并等待标题刷新
        orig_title = ctypes.create_unicode_buffer(256)
        kernel32.GetConsoleTitleW(orig_title, 256)
        unique_title = b"ascii_player_8A7B6C9D".decode("ascii")
        kernel32.SetConsoleTitleW(unique_title)
        time.sleep(0.1)
        # 通过窗口标题（不限制窗口类）查找hwnd（替代不可靠GetConsoleWindow）
        hwnd = user32.FindWindowW(None, unique_title)
        # 恢复原来标题
        kernel32.SetConsoleTitleW(orig_title.value)

        # Windows常量：3代表窗口最大化
        # 调用系统API把该窗口最大化
        if hwnd:
            sw_maximize = 3
            user32.ShowWindow(hwnd, sw_maximize)

    # 捕获Windows底层API错误、操作系统层面异常；出错直接pass静默跳过，程序继续跑
    except (ctypes.WinError, OSError):
        pass

# 单帧图片转ASCII字符画（把一帧 OpenCV 图像，转换成由字符组成的文本画面）
def frame_to_ascii(image_frame, char_cols: int):
    # 获取图像的高、宽（:2为获取前两个维度）
    # h, w = image_frame.shape[:2]
    # 等宽字体修正画面拉伸（动态计算）
    # aspect = (h / w) / FONT_ASPECT_RATIO
    # char_rows = int(char_cols * aspect)
    # 等宽字体修正画面拉伸（根据列数固定行数）
    char_rows = int(char_cols / FONT_ASPECT_RATIO * (9 / 16))

    # 缩放图片到字符画布（字符行列）的尺寸，彩色图转为灰度图
    gray_small = cv2.resize(image_frame, (char_cols, char_rows), interpolation=cv2.INTER_AREA)
    gray = cv2.cvtColor(gray_small, cv2.COLOR_BGR2GRAY)
    # alpha：对比度（1.4~2.0，越大反差于强）；beta：亮度偏移（负数压暗背景，-25~-10）
    gray = cv2.convertScaleAbs(gray, alpha=2.1, beta=-20)

    # pix_val：像素亮度（0~255），idx：亮度映射字符表下标（根据灰度图中该像素的亮度情况，确定用ASCII灰度字符表的第几个符号）；""、"\n"为分隔符
    output_lines = []
    for row in gray:  # type: ignore
        line_chars = []
        for pix_val in row:
            idx = int(pix_val / 255 * (len(CHAR_TABLE) - 1))
            line_chars.append(CHAR_TABLE[idx])
        output_lines.append("".join(line_chars))
    return "\n".join(output_lines)

# 视频播放：循环读取视频、控制视频帧率、输出字符动画（固定30fps，高帧率视频自动跳帧）
def ascii_video_play(video_file_path: str):
    # 函数使用全局变量 g_need_exit
    global g_need_exit
    # 打开视频文件
    cap = cv2.VideoCapture(video_file_path)
    if not cap.isOpened():
        print("❌ 视频打开失败！文件损坏或者解码器缺失")
        return

    # 读取视频帧率，计算原视频、输出目标的每帧间隔
    source_fps = cap.get(cv2.CAP_PROP_FPS)
    if source_fps <= 0:
        source_fps = 20
    source_frame_dt = 1.0 / source_fps
    target_dt = 1.0 / TARGET_FPS

    # 时间预算计时器（波动变化）
    time_budget = 0.0

    try:
        while True:
            if g_need_exit:
                break
            ret, raw_frame = cap.read()
            if not ret:
                break

            time_budget += source_frame_dt
            # 高帧率视频跳帧，如果为60帧，则前三帧保留第3帧（保证输出为20帧）
            if time_budget < target_dt:
                continue
            while time_budget >= target_dt:
                time_budget -= target_dt

            # 强制缩放源帧到固定1080p分辨率
            fixed_frame = cv2.resize(raw_frame, (TARGET_PIX_W, TARGET_PIX_H), interpolation=cv2.INTER_AREA)

            # 记录渲染开始的时间，渲染，打印
            render_start = time.time()
            ascii_art = frame_to_ascii(fixed_frame, CONSOLE_CHAR_COLS)  # type: ignore
            # subprocess.run("cls", shell=True, check=False)  原（清屏+打印） → 现（打印时移动光标并清除光标位置往下所有行内容：光标归位、内容擦除转义字符+画面文本）
            # print("\033[H\033[J" + ascii_art)  使用write和flush（立即将缓冲区内容推送给控制台）可避免自动换行的影响，且更适配高帧率场景
            sys.stdout.write("\033[H\033[J" + ascii_art)
            sys.stdout.flush()

            # 通过sleep补齐间隔，防止帧数超过20fps（若渲染+打印时间过长，视频以低帧率播放）
            render_cost = time.time() - render_start
            if render_cost < target_dt:
                time.sleep(target_dt - render_cost)
    finally:
        # 释放视频资源
        cap.release()
        subprocess.run("cls", shell=True, check=False)
        if not g_need_exit:
            print("✅ 视频播放结束")

# 后续优化思路：传入文件判断、视频比例跟随原比例进行缩小
if __name__ == "__main__":
    enable_virtual_terminal()
    maximize_console_window()

    if len(sys.argv) <= 1:
        print("👉 使用说明：直接将视频文件拖拽到这个python脚本上播放")
    else:
        video_path = sys.argv[1]
        if os.path.isfile(video_path):
            ascii_video_play(video_path)
        else:
            print("❌ 传入的不是有效文件")

    if not g_need_exit:
        input("\n按下回车键关闭窗口...")