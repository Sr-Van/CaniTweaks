"""Testes da raiz de composição: hooks de exceção e log de início."""
import logging
import sys
import threading
import unittest

from app.bootstrap import install_exception_hooks, log_startup
from app.domain.entities import SystemInfo


class LoggingEnabledTestCase(unittest.TestCase):
    """O pacote de testes desliga o logging (tests/__init__.py); aqui ele precisa estar ativo."""

    def setUp(self):
        logging.disable(logging.NOTSET)
        self.addCleanup(logging.disable, logging.CRITICAL)


class TestExceptionHooks(LoggingEnabledTestCase):
    def setUp(self):
        super().setUp()
        self._saved = (sys.excepthook, threading.excepthook)
        self.addCleanup(self._restore)
        install_exception_hooks()

    def _restore(self):
        sys.excepthook, threading.excepthook = self._saved

    def test_uncaught_exception_in_main_thread_is_logged(self):
        with self.assertLogs("app.crash", level="CRITICAL") as logs:
            try:
                raise ValueError("boom")
            except ValueError:
                sys.excepthook(*sys.exc_info())
        self.assertIn("boom", logs.output[0])

    def test_uncaught_exception_in_worker_thread_is_logged(self):
        def fail():
            raise RuntimeError("falha na thread")

        with self.assertLogs("app.crash", level="CRITICAL") as logs:
            worker = threading.Thread(target=fail, name="trabalho")
            worker.start()
            worker.join()
        self.assertIn("trabalho", logs.output[0])
        self.assertIn("falha na thread", logs.output[0])


class TestStartupLog(LoggingEnabledTestCase):
    def test_startup_line_has_version_windows_and_admin(self):
        info = SystemInfo(is_admin=False, windows_label="Windows 11 (build 26100)", windows_build=26100)
        with self.assertLogs("app", level="INFO") as logs:
            log_startup(info)
        self.assertIn("Windows 11 (build 26100)", logs.output[0])
        self.assertIn("administrador: não", logs.output[0])


if __name__ == "__main__":
    unittest.main()
