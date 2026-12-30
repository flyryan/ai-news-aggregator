"""The admin service answers requests on several threads with one store."""
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from admin_service.store import AdminStore


class ConcurrentRequestsTest(unittest.TestCase):
    def test_requests_at_the_same_moment_do_not_disturb_each_other(self):
        # The Hero screen and the strip of running work ask together.
        with tempfile.TemporaryDirectory() as folder:
            store = AdminStore(Path(folder) / "admin.sqlite3")
            self.addCleanup(store.close)

            def work(n: int) -> None:
                job = store.start_job("a@example.com", "hero-regen", f"job-{n:04}", {"n": n})
                self.assertEqual(store.job(job)["inputs"], {"n": n})
                self.assertEqual(store.last_job("hero-regen", f"job-{n:04}")["id"], job)
                store.finish_job(job, "ready")
                store.jobs(running=True)

            with ThreadPoolExecutor(8) as threads:
                list(threads.map(work, range(300)))
            self.assertEqual(store.jobs(running=True), [])
            self.assertEqual(len(store.jobs()), 300)
            self.assertEqual(len(store.recent_actions(limit=1000)), 300)


if __name__ == "__main__":
    unittest.main()
