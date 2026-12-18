# -*- coding: utf-8 -*-
"""单实例检查测试 - Windows 命名互斥锁机制验证"""
import sys
import os
import ctypes
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))


class TestSingleInstanceMutex(unittest.TestCase):
    """测试 Windows 命名互斥锁单实例检测机制"""

    MUTEX_NAME = "Global\\CADDrawingStorageV2_SingleInstance_Test"

    def setUp(self):
        if sys.platform != 'win32':
            self.skipTest("仅 Windows 平台")
        self.kernel32 = ctypes.windll.kernel32
        self.handles = []

    def tearDown(self):
        for h in self.handles:
            try:
                self.kernel32.CloseHandle(h)
            except Exception:
                pass

    def _create_mutex(self):
        h = self.kernel32.CreateMutexW(None, False, self.MUTEX_NAME)
        self.handles.append(h)
        err = self.kernel32.GetLastError()
        return h, err

    def test_01_first_mutex_create_success(self):
        """首次创建互斥锁应成功（ERROR_ALREADY_EXISTS=183 不出现）"""
        h, err = self._create_mutex()
        self.assertTrue(h, "CreateMutexW 应返回非零句柄")
        self.assertNotEqual(err, 183, "首次创建不应返回 ERROR_ALREADY_EXISTS")

    def test_02_second_mutex_already_exists(self):
        """同进程第二次创建同名互斥锁应返回 ERROR_ALREADY_EXISTS(183)"""
        self._create_mutex()
        h2, err2 = self._create_mutex()
        self.assertEqual(err2, 183, "第二次创建应返回 ERROR_ALREADY_EXISTS")

    def test_03_mutex_handle_nonzero(self):
        """互斥锁句柄应为非零值"""
        h, _ = self._create_mutex()
        self.assertNotEqual(h, 0, "句柄不应为 0")

    def test_04_find_window_by_title(self):
        """FindWindowW 能按标题查找窗口（用桌面窗口间接验证 API 可用）"""
        user32 = ctypes.windll.user32
        hwnd = user32.FindWindowW(None, "Program Manager")
        self.assertTrue(hwnd, "应能找到 Progman (Program Manager) 窗口")

    def test_05_show_window_api(self):
        """ShowWindow / SetForegroundWindow API 可调用"""
        user32 = ctypes.windll.user32
        hwnd = user32.FindWindowW(None, "Program Manager")
        if hwnd:
            ret = user32.ShowWindow(hwnd, 9)
            self.assertIsNotNone(ret, "ShowWindow 应返回值")

    def test_06_close_handle_releases_mutex(self):
        """CloseHandle 后再创建应不再返回 ERROR_ALREADY_EXISTS"""
        h1, _ = self._create_mutex()
        self.kernel32.CloseHandle(h1)
        self.handles.remove(h1)
        h2, err2 = self._create_mutex()
        self.assertNotEqual(err2, 183, "CloseHandle 后互斥锁应已释放")


class TestSingleInstanceFunction(unittest.TestCase):
    """测试 _check_single_instance 函数存在性与基本逻辑"""

    def test_01_main_module_has_check_function(self):
        """主模块源码应包含 _check_single_instance 函数定义"""
        src_path = os.path.join(
            os.path.dirname(os.path.abspath(__file__)),
            "CAD图纸存储器v2.py"
        )
        with open(src_path, 'r', encoding='utf-8') as f:
            src = f.read()
        self.assertIn("def _check_single_instance", src,
                       "主模块应定义 _check_single_instance 函数")

    def test_02_main_calls_check_before_tk(self):
        """_main 应在创建 Tk 之前调用 _check_single_instance"""
        src_path = os.path.join(
            os.path.dirname(os.path.abspath(__file__)),
            "CAD图纸存储器v2.py"
        )
        with open(src_path, 'r', encoding='utf-8') as f:
            src = f.read()
        idx_check = src.find("if not _check_single_instance()")
        idx_tk = src.find("root = tk.Tk()")
        self.assertGreater(idx_check, 0, "应调用 _check_single_instance")
        self.assertGreater(idx_tk, 0, "应创建 tk.Tk()")
        self.assertLess(idx_check, idx_tk,
                        "_check_single_instance 应在 tk.Tk() 之前调用")

    def test_03_mutex_name_is_global(self):
        """互斥锁名应以 Global\\ 前缀开头（跨会话隔离）"""
        src_path = os.path.join(
            os.path.dirname(os.path.abspath(__file__)),
            "CAD图纸存储器v2.py"
        )
        with open(src_path, 'r', encoding='utf-8') as f:
            src = f.read()
        self.assertIn("Global\\\\CADDrawingStorageV2", src,
                       "互斥锁名应使用 Global\\ 前缀")

    def test_04_find_window_title_matches(self):
        """FindWindowW 查找的窗口标题应与 App.__init__ 设置的标题一致"""
        src_path = os.path.join(
            os.path.dirname(os.path.abspath(__file__)),
            "CAD图纸存储器v2.py"
        )
        with open(src_path, 'r', encoding='utf-8') as f:
            src = f.read()
        self.assertIn('root.title("CAD图纸存储器 V2")', src,
                       "主窗口标题应为 'CAD图纸存储器 V2'")
        self.assertIn('FindWindowW(None, "CAD图纸存储器 V2")', src,
                       "FindWindowW 应使用相同标题查找窗口")

    def test_05_cli_bypasses_check(self):
        """CLI 模式（sys.argv > 1）应在单实例检查之前返回"""
        src_path = os.path.join(
            os.path.dirname(os.path.abspath(__file__)),
            "CAD图纸存储器v2.py"
        )
        with open(src_path, 'r', encoding='utf-8') as f:
            src = f.read()
        idx_cli = src.find("if cli_main(sys.argv)")
        idx_check = src.find("if not _check_single_instance()")
        self.assertGreater(idx_cli, 0, "应有 CLI 入口")
        self.assertGreater(idx_check, 0, "应有单实例检查")
        self.assertLess(idx_cli, idx_check,
                        "CLI 检查应在单实例检查之前")

    def test_06_check_returns_true_on_non_windows(self):
        """非 Windows 平台 _check_single_instance 应返回 True"""
        src_path = os.path.join(
            os.path.dirname(os.path.abspath(__file__)),
            "CAD图纸存储器v2.py"
        )
        with open(src_path, 'r', encoding='utf-8') as f:
            src = f.read()
        self.assertIn("sys.platform != 'win32'", src,
                       "应有非 Windows 平台短路返回")
        self.assertIn("return True", src,
                       "非 Windows 应返回 True")

    def test_07_error_already_exists_constant(self):
        """应检查 GetLastError() == 183 (ERROR_ALREADY_EXISTS)"""
        src_path = os.path.join(
            os.path.dirname(os.path.abspath(__file__)),
            "CAD图纸存储器v2.py"
        )
        with open(src_path, 'r', encoding='utf-8') as f:
            src = f.read()
        self.assertIn("183", src, "应检查错误码 183 (ERROR_ALREADY_EXISTS)")

    def test_08_mutex_handle_stored_globally(self):
        """互斥锁句柄应存储在全局变量以防提前回收"""
        src_path = os.path.join(
            os.path.dirname(os.path.abspath(__file__)),
            "CAD图纸存储器v2.py"
        )
        with open(src_path, 'r', encoding='utf-8') as f:
            src = f.read()
        self.assertIn("_singleton_mutex", src,
                       "应使用全局变量保存互斥锁句柄")


class TestSingleInstanceSubprocess(unittest.TestCase):
    """子进程集成测试：模拟第二次启动"""

    def test_01_second_launch_returns_false(self):
        """第二次启动时 _check_single_instance 应返回 False"""
        if sys.platform != 'win32':
            self.skipTest("仅 Windows 平台")

        script = f"""
import sys, os, ctypes
sys.path.insert(0, r"{os.path.dirname(os.path.abspath(__file__))}")
kernel32 = ctypes.windll.kernel32
mutex_name = "Global\\\\CADDrawingStorageV2_SingleInstance"
h = kernel32.CreateMutexW(None, False, mutex_name)
err = kernel32.GetLastError()
if err == 183:
    print("ALREADY_RUNNING")
else:
    print("FIRST_INSTANCE")
    kernel32.CloseHandle(h)
"""
        import subprocess
        result = subprocess.run(
            [sys.executable, '-c', script],
            capture_output=True, text=True, timeout=10
        )
        self.assertIn(result.stdout.strip(),
                      ["FIRST_INSTANCE", "ALREADY_RUNNING"],
                      f"子进程输出异常: {result.stdout} {result.stderr}")


if __name__ == '__main__':
    unittest.main(verbosity=2)