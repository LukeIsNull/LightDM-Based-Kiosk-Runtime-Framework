"""手写识别：用 Zinnia（离线开源手写识别引擎）识别单字。

选型原因：
    字模/印刷体 OCR 对手写都不行；Zinnia 是专门做**在线手写**识别的开源
    引擎（SVM），配合 tegaki 的中文模型就能识别汉字笔画。

接入方式：
    通过 ctypes 直接调用 libzinnia，不依赖各发行版打包情况不一的 Python
    绑定；模型路径按常见位置搜索，无需额外配置。

数据流：
    前端提交笔画的原始坐标（多笔），这里等比归一化到 300×300 后交给
    Zinnia 分类，返回候选字列表由用户点选。
"""

from __future__ import annotations

import ctypes
import logging
import os
import threading

LOG = logging.getLogger(__name__)

# 引擎与模型随安装包一起下发（/usr/lib/kiosk/zinnia），不依赖发行版仓库
BUNDLED_DIR = "/usr/lib/kiosk/zinnia"

LIB_CANDIDATES = (
    os.path.join(BUNDLED_DIR, "libzinnia.so.0"),
    "libzinnia.so.0",
    "libzinnia.so",
)

# 模型搜索顺序：包内自带优先，其次系统安装的 tegaki 模型包
MODEL_CANDIDATES = (
    os.path.join(BUNDLED_DIR, "handwriting-zh_CN.model"),
    "/usr/share/tegaki/models/zinnia/handwriting-zh_CN.model",
    "/usr/share/zinnia/model/handwriting-zh_CN.model",
    "/usr/share/tegaki/models/zinnia/handwriting-zh_TW.model",
)

CANVAS = 300        # Zinnia 推荐的书写区尺寸
MARGIN = 30         # 归一化时四周留白
DEFAULT_LIMIT = 10  # 候选个数


class HandwriteError(RuntimeError):
    """手写识别不可用或失败，message 直接展示给现场用户。"""


def find_model() -> str:
    for path in MODEL_CANDIDATES:
        if os.path.isfile(path):
            return path
    raise HandwriteError("未安装中文手写模型（tegaki-zinnia-simplified-chinese）")


def normalize(strokes, canvas: int = CANVAS, margin: int = MARGIN):
    """把任意坐标系下的笔画等比缩放居中到 canvas×canvas。

    strokes: [[(x, y), ...], ...]；返回同样结构、整数坐标的列表。
    """
    points = [pt for stroke in strokes for pt in stroke]
    if not points:
        return []
    xs = [pt[0] for pt in points]
    ys = [pt[1] for pt in points]
    min_x, max_x = min(xs), max(xs)
    min_y, max_y = min(ys), max(ys)
    width = max(max_x - min_x, 1)
    height = max(max_y - min_y, 1)
    inner = max(canvas - margin * 2, 10)
    scale = float(inner) / max(width, height)
    offset_x = (canvas - width * scale) / 2.0
    offset_y = (canvas - height * scale) / 2.0

    result = []
    for stroke in strokes:
        out = []
        for x, y in stroke:
            out.append((
                int(round((x - min_x) * scale + offset_x)),
                int(round((y - min_y) * scale + offset_y)),
            ))
        if out:
            result.append(out)
    return result


class _Lib:
    """libzinnia 的 ctypes 封装。"""

    def __init__(self):
        errors = []
        for name in LIB_CANDIDATES:
            if os.path.isabs(name) and not os.path.isfile(name):
                errors.append("%s: 文件不存在" % name)
                continue
            try:
                self.cdll = ctypes.CDLL(name)
                LOG.info("已加载手写引擎: %s", name)
                break
            except OSError as exc:
                errors.append("%s: %s" % (name, exc))
        else:
            # 把每个候选路径的失败原因都打出来，否则只会看到最后一个
            LOG.error("libzinnia 加载失败: %s", " | ".join(errors))
            raise HandwriteError("手写识别引擎缺失（libzinnia）：%s" % errors[0])
        self._declare()

    def _declare(self):
        d = self.cdll
        d.zinnia_recognizer_new.restype = ctypes.c_void_p
        d.zinnia_recognizer_open.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
        d.zinnia_recognizer_open.restype = ctypes.c_int
        d.zinnia_recognizer_destroy.argtypes = [ctypes.c_void_p]

        # classify 返回的是 zinnia_result_t*，结果必须走 zinnia_result_* 读取；
        # 用 zinnia_recognizer_value() 取到的是"模型字典里的第 i 个字"，与输入无关。
        d.zinnia_recognizer_classify.argtypes = [
            ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t,
        ]
        d.zinnia_recognizer_classify.restype = ctypes.c_void_p
        d.zinnia_result_size.argtypes = [ctypes.c_void_p]
        d.zinnia_result_size.restype = ctypes.c_size_t
        d.zinnia_result_value.argtypes = [ctypes.c_void_p, ctypes.c_size_t]
        d.zinnia_result_value.restype = ctypes.c_char_p
        d.zinnia_result_destroy.argtypes = [ctypes.c_void_p]

        d.zinnia_character_new.restype = ctypes.c_void_p
        d.zinnia_character_clear.argtypes = [ctypes.c_void_p]
        d.zinnia_character_set_width.argtypes = [ctypes.c_void_p, ctypes.c_size_t]
        d.zinnia_character_set_height.argtypes = [ctypes.c_void_p, ctypes.c_size_t]
        # 坐标是 int，不是 size_t（头文件：... size_t id, int x, int y）
        d.zinnia_character_add.argtypes = [
            ctypes.c_void_p, ctypes.c_size_t, ctypes.c_int, ctypes.c_int,
        ]
        d.zinnia_character_add.restype = ctypes.c_int
        d.zinnia_character_strokes_size.argtypes = [ctypes.c_void_p]
        d.zinnia_character_strokes_size.restype = ctypes.c_size_t


class _Engine:
    """进程内单例：模型加载一次（约十几 MB），之后复用。"""

    def __init__(self):
        self._lock = threading.Lock()
        self._lib = None
        self._recognizer = None
        self._character = None

    def _ensure_open(self):
        if self._recognizer:
            return
        if self._lib is None:
            self._lib = _Lib()
        model = find_model()
        recognizer = self._lib.cdll.zinnia_recognizer_new()
        if not recognizer:
            raise HandwriteError("手写识别引擎初始化失败")
        if not self._lib.cdll.zinnia_recognizer_open(
                recognizer, model.encode("utf-8")):
            self._lib.cdll.zinnia_recognizer_destroy(recognizer)
            raise HandwriteError("手写模型加载失败：%s" % model)
        self._recognizer = recognizer
        self._character = self._lib.cdll.zinnia_character_new()
        LOG.info("手写模型已加载: %s", model)

    def recognize(self, strokes, limit: int = DEFAULT_LIMIT):
        points = normalize(strokes)
        if not points:
            return []
        with self._lock:
            self._ensure_open()
            d = self._lib.cdll
            char = self._character
            d.zinnia_character_clear(char)
            d.zinnia_character_set_width(char, CANVAS)
            d.zinnia_character_set_height(char, CANVAS)
            for index, stroke in enumerate(points):
                for x, y in stroke:
                    d.zinnia_character_add(char, index,
                                           max(0, min(CANVAS - 1, x)),
                                           max(0, min(CANVAS - 1, y)))

            # 笔画没写进去时 classify 只会按先验返回字典里的前几个字，
            # 这里显式拦住，避免把"空结果"当成识别结果返回给界面。
            if not d.zinnia_character_strokes_size(char):
                LOG.error("笔画未写入 Zinnia 字符对象（%d 笔）", len(points))
                return []

            handle = d.zinnia_recognizer_classify(self._recognizer, char, limit)
            if not handle:
                LOG.warning("Zinnia 分类返回空")
                return []
            try:
                total = d.zinnia_result_size(handle)
                chars = []
                for i in range(min(total, limit)):
                    raw = d.zinnia_result_value(handle, i)
                    if not raw:
                        continue
                    text = raw.decode("utf-8", "replace").strip()
                    if text:
                        chars.append(text)
                return chars
            finally:
                d.zinnia_result_destroy(handle)


_ENGINE = _Engine()


def recognize(strokes, limit: int = DEFAULT_LIMIT):
    """识别一笔或多笔手写，返回候选字列表（可能为空）。"""
    if not isinstance(strokes, (list, tuple)) or not strokes:
        return []
    cleaned = []
    for stroke in strokes:
        if not isinstance(stroke, (list, tuple)):
            continue
        points = []
        for point in stroke:
            if isinstance(point, (list, tuple)) and len(point) >= 2:
                try:
                    points.append((float(point[0]), float(point[1])))
                except (TypeError, ValueError):
                    continue
        if points:
            cleaned.append(points)
    return _ENGINE.recognize(cleaned, limit)


def preload() -> None:
    """后台预热：首次加载模型要读十几 MB，放到线程里避免第一次识别卡顿。"""
    try:
        with _ENGINE._lock:                      # noqa: SLF001
            _ENGINE._ensure_open()
    except HandwriteError as exc:
        LOG.warning("手写引擎预热失败: %s", exc)
    except Exception:                            # noqa: BLE001
        LOG.exception("手写引擎预热异常")
