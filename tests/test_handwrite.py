"""kiosk.client.handwrite 单元测试：不依赖真实 libzinnia / 模型文件。"""

import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

from kiosk.client import handwrite  # noqa: E402


class NormalizeTest(unittest.TestCase):
    def test_empty(self):
        self.assertEqual(handwrite.normalize([]), [])
        self.assertEqual(handwrite.normalize([[]]), [])

    def test_scaled_into_canvas(self):
        strokes = [[(0, 0), (100, 0)], [(100, 0), (100, 100)]]
        out = handwrite.normalize(strokes, canvas=300, margin=30)
        xs = [pt[0] for stroke in out for pt in stroke]
        ys = [pt[1] for stroke in out for pt in stroke]
        self.assertGreaterEqual(min(xs), 0)
        self.assertLessEqual(max(xs), 300)
        self.assertGreaterEqual(min(ys), 0)
        self.assertLessEqual(max(ys), 300)
        # 等比缩放后应占满内部区域（两侧各留 30）
        self.assertAlmostEqual(min(xs), 30, delta=1)
        self.assertAlmostEqual(max(xs), 270, delta=1)

    def test_centered(self):
        # 一个很扁的横线：垂直方向应居中
        out = handwrite.normalize([[(0, 0), (200, 0)]], canvas=300, margin=30)
        ys = [pt[1] for stroke in out for pt in stroke]
        self.assertAlmostEqual(sum(ys) / float(len(ys)), 150, delta=1)

    def test_coordinates_are_int(self):
        out = handwrite.normalize([[(0.4, 0.7), (99.6, 33.2)]])
        for stroke in out:
            for x, y in stroke:
                self.assertIsInstance(x, int)
                self.assertIsInstance(y, int)

    def test_stroke_count_preserved(self):
        strokes = [[(0, 0), (10, 10)], [(10, 10), (20, 0)], [(20, 0), (30, 10)]]
        self.assertEqual(len(handwrite.normalize(strokes)), 3)


class FindModelTest(unittest.TestCase):
    def test_missing_model(self):
        with mock.patch.object(handwrite, "MODEL_CANDIDATES", ("/nonexistent/a.model",)):
            with self.assertRaises(handwrite.HandwriteError) as ctx:
                handwrite.find_model()
        self.assertIn("tegaki", str(ctx.exception))

    def test_found(self):
        with mock.patch.object(handwrite.os.path, "isfile", return_value=True):
            self.assertTrue(handwrite.find_model().endswith(".model"))

    def test_bundled_model_preferred(self):
        seen = []

        def fake_isfile(path):
            seen.append(path)
            return path.startswith(handwrite.BUNDLED_DIR)

        with mock.patch.object(handwrite.os.path, "isfile", side_effect=fake_isfile):
            model = handwrite.find_model()
        self.assertTrue(model.startswith(handwrite.BUNDLED_DIR))


class LibTest(unittest.TestCase):
    def test_missing_library(self):
        with mock.patch.object(handwrite, "LIB_CANDIDATES", ("/nonexistent/libzinnia.so.0",)):
            with self.assertRaises(handwrite.HandwriteError) as ctx:
                handwrite._Lib()
        self.assertIn("libzinnia", str(ctx.exception))

    def test_bundled_library_preferred(self):
        used = []

        def fake_cdll(name):
            used.append(name)
            return mock.Mock()

        with mock.patch.object(handwrite.os.path, "isfile", return_value=True):
            with mock.patch.object(handwrite.ctypes, "CDLL", fake_cdll):
                handwrite._Lib()
        self.assertTrue(used[0].startswith(handwrite.BUNDLED_DIR))


class ClassifyTest(unittest.TestCase):
    """回归：结果必须从 zinnia_result_* 取，而不是模型字典序号接口。"""

    def _fake_cdll(self):
        d = mock.Mock()
        d.zinnia_character_new.return_value = 11
        d.zinnia_recognizer_new.return_value = 22
        d.zinnia_recognizer_open.return_value = 1
        d.zinnia_character_strokes_size.return_value = 2
        d.zinnia_recognizer_classify.return_value = 33
        d.zinnia_result_size.return_value = 2
        d.zinnia_result_value.side_effect = ["口".encode("utf-8"), "回".encode("utf-8")]
        return d

    def _engine(self, d):
        engine = handwrite._Engine()
        engine._lib = mock.Mock(cdll=d)
        engine._recognizer = 22
        engine._character = 11
        return engine

    def test_reads_classification_results(self):
        d = self._fake_cdll()
        chars = self._engine(d).recognize([[(0, 0), (10, 10)]])
        self.assertEqual(chars, ["口", "回"])
        d.zinnia_result_destroy.assert_called_once_with(33)
        # 旧实现的错误用法：按模型字典序号取值
        self.assertFalse(d.zinnia_recognizer_value.called)

    def test_empty_strokes_skips_classify(self):
        d = self._fake_cdll()
        d.zinnia_character_strokes_size.return_value = 0
        self.assertEqual(self._engine(d).recognize([[(0, 0), (10, 10)]]), [])
        self.assertFalse(d.zinnia_recognizer_classify.called)

    def test_null_result_handle(self):
        d = self._fake_cdll()
        d.zinnia_recognizer_classify.return_value = None
        self.assertEqual(self._engine(d).recognize([[(0, 0), (10, 10)]]), [])

    def test_limit_applied(self):
        d = self._fake_cdll()
        d.zinnia_result_size.return_value = 50
        d.zinnia_result_value.side_effect = None
        d.zinnia_result_value.return_value = "字".encode("utf-8")
        chars = self._engine(d).recognize([[(0, 0), (10, 10)]], limit=3)
        self.assertEqual(len(chars), 3)


class RecognizeInputTest(unittest.TestCase):
    def test_rejects_bad_input(self):
        self.assertEqual(handwrite.recognize(None), [])
        self.assertEqual(handwrite.recognize([]), [])
        self.assertEqual(handwrite.recognize("abc"), [])
        self.assertEqual(handwrite.recognize([[1, 2, 3]]), [])

    def test_filters_bad_points(self):
        captured = {}

        def fake_recognize(strokes, limit=handwrite.DEFAULT_LIMIT):
            captured["strokes"] = strokes
            return ["好"]

        engine = mock.Mock()
        engine.recognize.side_effect = fake_recognize
        with mock.patch.object(handwrite, "_ENGINE", engine):
            chars = handwrite.recognize([
                [(0, 0), ("bad", 1), (10, 10)],
                [None],
                [(5, 5)],
            ])
        self.assertEqual(chars, ["好"])
        self.assertEqual(len(captured["strokes"]), 2)   # 第 2 笔全是坏点被丢弃
        self.assertEqual(len(captured["strokes"][0]), 2)


if __name__ == "__main__":
    unittest.main()
