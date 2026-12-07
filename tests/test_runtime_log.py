"""RTDB 按天运行日志文件引擎、90 天可配置清理与查询回归测试。"""
from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
import tempfile
import unittest

from web.runtime_log import DailyRuntimeLogger, render_runtime_log_viewer_html


class RuntimeLogTests(unittest.TestCase):
    def test_daily_log_filter_and_retention_cleanup(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            log_dir = Path(tmp) / "logs"
            rlog = DailyRuntimeLogger(log_dir, module="rtdb", env_prefix="RTDB")
            self.assertEqual(rlog.get_retention_days(), 90)

            rlog.log("ERROR", "sampler", "write_failed", "写入采样样本失败", details={"db": "demo.db"})
            rlog.log("WARNING", "receipts", "delivery_failed", "回执投递失败")
            rlog.log("INFO", "task", "done", "后台任务完成", file_tag="task")

            # 创建超期 100 天的旧日志文件
            old_day = (datetime.now() - timedelta(days=100)).strftime("%Y%m%d")
            old_file = log_dir / f"rtdb-runtime-{old_day}.log"
            old_file.write_text("2025-01-01 00:00:01.000 [ERROR] [sampler] [old] expired\n", encoding="utf-8")

            # 按名称过滤与按日期过滤
            listing = rlog.list_files(name_filter="task")
            self.assertEqual(len(listing["files"]), 1)
            self.assertIn("rtdb-task-", listing["files"][0]["name"])

            today = datetime.now().strftime("%Y-%m-%d")
            today_list = rlog.list_files(date_str=today)
            self.assertEqual(len(today_list["files"]), 2)

            # 按类型与关键字过滤
            read_res = rlog.read_logs(date_str=today, name_filter="runtime", log_type="sampler", keyword="样本")
            self.assertEqual(read_res["matched_lines"], 1)
            self.assertEqual(read_res["items"][0]["level"], "ERROR")
            self.assertIn("sampler", read_res["types"])
            self.assertIn("receipts", read_res["types"])

            # 清理 90 天前的过期文件
            cleaned = rlog.cleanup_expired(force=True)
            self.assertEqual(cleaned["removed_files"], 1)
            self.assertFalse(old_file.exists())

            # 设置保留天数
            cfg = rlog.set_retention_days(30)
            self.assertEqual(cfg["retention_days"], 30)
            self.assertEqual(rlog.get_retention_days(), 30)

            # 限频去重测试
            self.assertTrue(rlog.log_throttled("k1", "ERROR", "sampler", "loop", "同一异常", cooldown_sec=60.0))
            self.assertFalse(rlog.log_throttled("k1", "ERROR", "sampler", "loop", "同一异常", cooldown_sec=60.0))
            self.assertTrue(rlog.clear_throttle("k1", "已恢复", log_type="sampler"))

            html_doc = render_runtime_log_viewer_html(module_title="RTDB 运行日志", api_prefix="/api/manage/runtime-logs")
            self.assertIn("datePicker", html_doc)
            self.assertIn("nameFilter", html_doc)
            self.assertIn("typeSel", html_doc)
            self.assertIn("kwInput", html_doc)


if __name__ == "__main__":
    unittest.main()
