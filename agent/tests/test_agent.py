from dataclasses import replace
from datetime import datetime, timedelta, timezone
import hashlib
import io
import json
from pathlib import Path
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import patch

from agent.campus_print_agent import Agent, ApiClient, Config, Executor, InstanceLock, State, RetryableApiError, main as agent_main, reconnect_delay, run_agent


PDF = b"%PDF-1.4\n% agent recovery test fixture\n"


def make_task(**changes):
    task = {
        "id": "order-1", "execution_id": "execution-1", "lease_token": "test-lease",
        "lease_expires_at": (datetime.now(timezone.utc) + timedelta(minutes=10)).isoformat(),
        "download_url": "/api/agent/tasks/order-1/document",
        "sha256": hashlib.sha256(PDF).hexdigest(),
        "settings": {"copies": 2, "duplex": True, "page_range": "all", "paper": "A4"},
    }
    task.update(changes)
    return task


class FakeClient:
    def __init__(self):
        self.events = []
        self.reject_completed = False
        self.running_status = "running"
        self.heartbeats = []
        self.retention_hours = 24
        self.server_statuses = {}
        self.register_calls = 0
        self.register_failures = 0
        self.tasks = []

    def register(self, payload):
        self.register_calls += 1
        if self.register_calls <= self.register_failures:
            raise RuntimeError("offline during registration")
        return {"device_id": "sim-hp-01"}

    def heartbeat(self, payload):
        self.heartbeats.append(dict(payload))
        return {"ok": True, "retention": {"completed_pdf_hours": self.retention_hours},
                "execution_statuses": self.server_statuses}

    def claim(self, payload):
        return self.tasks.pop(0) if self.tasks else None

    def report(self, task_id, payload):
        self.events.append(dict(payload))
        if self.reject_completed and payload["status"] == "completed":
            raise RuntimeError("connection lost after output")
        status = self.running_status if payload["status"] == "running" else payload["status"]
        return {"accepted": True, "duplicate": False, "print_status": status}

    def download(self, task, target):
        target.write_bytes(PDF)
        return target


class FakeExecutor:
    def __init__(self, exception=None, status="completed"):
        self.calls = 0
        self.exception = exception
        self.status = status

    def prepare(self, task, path):
        pass

    def execute(self, task, path):
        self.calls += 1
        if self.exception:
            raise self.exception
        return self.status, "simulated output"


class ProcessDeath(BaseException):
    pass


class AgentTestCase(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.directory = Path(self.temp.name)
        self.config = Config("http://127.0.0.1:8000", "test-token", self.directory, simulation_seconds=0)
        self.state = State(self.directory)
        self.client = FakeClient()
        self.executor = FakeExecutor()
        self.agent = Agent(self.config, self.state, self.client, self.executor)

    def tearDown(self):
        self.state.close()
        self.temp.cleanup()


class AgentRecoveryTests(AgentTestCase):
    def test_disconnect_after_output_replays_event_without_reprinting(self):
        self.client.reject_completed = True
        with self.assertRaises(RuntimeError):
            self.agent.process(make_task())
        self.assertEqual(1, self.executor.calls)
        self.assertEqual("completed", self.state.execution("execution-1")["phase"])
        event_id = json.loads(self.state.pending()[0]["payload"])["event_id"]
        self.client.reject_completed = False
        self.agent.flush_reports()
        self.agent.process(make_task())
        self.assertEqual(1, self.executor.calls)
        completed = [event for event in self.client.events if event["status"] == "completed"]
        self.assertEqual({event_id}, {event["event_id"] for event in completed})
        self.assertTrue(all(event["simulation"] for event in completed))

    def test_restart_between_submission_intent_and_result_never_reprints(self):
        self.executor.exception = ProcessDeath()
        with self.assertRaises(ProcessDeath):
            self.agent.process(make_task())
        self.assertEqual("submitting", self.state.execution("execution-1")["phase"])
        self.state.close()
        self.state = State(self.directory)
        self.assertEqual(1, self.state.recover_interrupted())
        new_executor = FakeExecutor()
        restarted = Agent(self.config, self.state, self.client, new_executor)
        restarted.process(make_task())
        self.assertEqual(0, new_executor.calls)
        self.assertEqual("needs_confirmation", self.state.execution("execution-1")["phase"])
        self.assertEqual("needs_confirmation", self.client.events[-1]["status"])

    def test_timeout_or_unknown_submission_requires_human_confirmation(self):
        self.executor.exception = subprocess.TimeoutExpired("sumatra", 90)
        self.agent.process(make_task())
        self.agent.process(make_task())
        self.assertEqual(1, self.executor.calls)
        self.assertEqual("needs_confirmation", self.state.execution("execution-1")["phase"])

    def test_new_execution_id_does_not_reprint_same_order(self):
        self.agent.process(make_task())
        self.agent.process(make_task(execution_id="execution-2"))
        self.assertEqual(1, self.executor.calls)
        self.assertEqual("needs_confirmation", self.state.execution("execution-2")["phase"])

    def test_restart_before_submission_ends_attempt_without_reprinting(self):
        self.state.accept(make_task())
        self.state.transition("execution-1", "prepared", "running", "ready", True)
        self.state.recover_interrupted()
        self.agent.process(make_task())
        self.assertEqual(0, self.executor.calls)
        self.assertEqual("failed", self.state.execution("execution-1")["phase"])

    def test_expired_lease_cannot_start_output(self):
        self.agent.process(make_task(lease_expires_at="2020-01-01T00:00:00+00:00"))
        self.assertEqual(0, self.executor.calls)
        self.assertEqual("failed", self.state.execution("execution-1")["phase"])

    def test_accepted_late_running_event_is_not_permission_to_print(self):
        self.client.running_status = "needs_confirmation"
        self.agent.process(make_task())
        self.assertEqual(0, self.executor.calls)
        self.assertEqual("failed", self.state.execution("execution-1")["phase"])

    def test_successful_driver_submission_is_not_physical_completion(self):
        real_executor = FakeExecutor(status="submitted")
        real_agent = Agent(replace(self.config, mode="windows"), self.state, self.client, real_executor)
        real_agent.process(make_task())
        self.assertEqual("submitted", self.client.events[-1]["status"])
        self.assertFalse(self.client.events[-1]["simulation"])

    def test_identity_cannot_silently_change_for_existing_state(self):
        with self.assertRaisesRegex(ValueError, "不一致"):
            State(self.directory, "new-agent-id")

    def test_live_instance_cannot_be_mistaken_for_restart(self):
        lock = InstanceLock(self.directory)
        try:
            with self.assertRaises(RuntimeError):
                InstanceLock(self.directory)
        finally:
            lock.close()


class DownloadAndExecutionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.directory = Path(self.temp.name)
        self.config = Config("http://127.0.0.1:8000", "test-token", self.directory)

    def tearDown(self):
        self.temp.cleanup()

    def test_corrupt_download_is_removed_before_execution(self):
        client = ApiClient(self.config)
        target = self.directory / "test.pdf"
        with patch.object(client, "_request", return_value=io.BytesIO(b"corrupt")):
            with self.assertRaisesRegex(ValueError, "校验失败"):
                client.download(make_task(), target)
        self.assertFalse(target.exists())
        self.assertFalse(target.with_suffix(".part").exists())

    def test_download_cannot_send_credentials_to_another_origin(self):
        client = ApiClient(self.config)
        with self.assertRaisesRegex(ValueError, "其他服务器"):
            client._url("https://untrusted.invalid/document")

    def test_windows_executor_requires_explicit_enablement(self):
        document = self.directory / "document.pdf"
        document.write_bytes(PDF)
        config = replace(self.config, mode="windows")
        with self.assertRaises(ValueError):
            Executor(config).prepare(make_task(), document)

    def test_sumatra_settings_are_explicit_and_never_passed_through_shell(self):
        document = self.directory / "document.pdf"
        document.write_bytes(PDF)
        config = replace(self.config, mode="windows", printer_name="HP M233dw", sumatra_path=str(self.directory / "SumatraPDF.exe"), real_print_enabled=True)
        with patch("agent.campus_print_agent.subprocess.run", return_value=subprocess.CompletedProcess([], 0)) as run:
            status, _ = Executor(config).execute(make_task(), document)
        self.assertEqual("submitted", status)
        self.assertFalse(run.call_args.kwargs["shell"])
        command = run.call_args.args[0]
        self.assertEqual("HP M233dw", command[command.index("-print-to") + 1])
        self.assertIn("2x,duplexlong,monochrome,paper=A4,fit,collate", command)

    def test_no_space_does_not_start_download_or_leave_partial_file(self):
        client = ApiClient(self.config)
        target = self.directory / "test.pdf"
        with patch("agent.campus_print_agent.shutil.disk_usage") as disk, patch.object(client, "_request") as http:
            disk.return_value.free = 0
            with self.assertRaisesRegex(ValueError, "磁盘空间不足"):
                client.download(make_task(), target)
            http.assert_not_called()
        self.assertFalse(target.exists())
        self.assertFalse(target.with_suffix(".part").exists())

    def test_running_out_of_space_during_stream_removes_partial(self):
        client = ApiClient(self.config)
        target = self.directory / "test.pdf"
        enough = type("Disk", (), {"free": 1024 * 1024 * 1024})()
        empty = type("Disk", (), {"free": 0})()
        with patch("agent.campus_print_agent.shutil.disk_usage", side_effect=[enough, empty]), \
                patch.object(client, "_request", return_value=io.BytesIO(PDF)):
            with self.assertRaisesRegex(ValueError, "磁盘空间不足"):
                client.download(make_task(), target)
        self.assertFalse(target.exists())
        self.assertFalse(target.with_suffix(".part").exists())

    def test_slow_download_total_deadline_prevents_submission_and_cleans_partial(self):
        client = ApiClient(self.config)
        target = self.directory / "test.pdf"
        with patch("agent.campus_print_agent.time.monotonic", side_effect=[0, 121]), \
                patch.object(client, "_request", return_value=io.BytesIO(PDF)):
            with self.assertRaisesRegex(TimeoutError, "总时限"):
                client.download(make_task(), target)
        self.assertFalse(target.exists())
        self.assertFalse(target.with_suffix(".part").exists())

    def test_socket_timeout_is_reported_without_credential_or_lease_url(self):
        client = ApiClient(self.config)
        with patch.object(client.opener, "open", side_effect=TimeoutError("socket timed out")):
            with self.assertRaisesRegex(RuntimeError, "暂时无法连接") as result:
                client.post("/api/agent/heartbeat", {})
        self.assertNotIn("test-token", str(result.exception))


class ReconnectAndRetentionTests(AgentTestCase):

    def test_initial_outage_retries_registration_with_backoff_and_single_recovery(self):
        self.client.register_failures = 2
        waits = []

        def wait(seconds):
            waits.append(seconds)
            if len(waits) == 3:
                self.agent._stop.set()

        with patch.object(self.state, "recover_interrupted", wraps=self.state.recover_interrupted) as recover:
            self.assertEqual(0, run_agent(self.agent, wait=wait))
            self.assertEqual(1, recover.call_count)
        self.assertEqual(3, self.client.register_calls)
        self.assertGreaterEqual(waits[0], .8)
        self.assertLessEqual(waits[0], 1.2)
        self.assertGreaterEqual(waits[1], 1.6)
        self.assertLessEqual(waits[1], 2.4)

    def test_reconnect_after_lost_terminal_report_only_replays_event(self):
        self.client.tasks = [make_task()]
        self.client.reject_completed = True

        def wait(_seconds):
            if self.client.reject_completed:
                self.client.reject_completed = False
            else:
                self.agent._stop.set()

        self.assertEqual(0, run_agent(self.agent, wait=wait))
        self.assertEqual(1, self.executor.calls)
        self.assertEqual(2, self.client.register_calls)
        events = [e["event_id"] for e in self.client.events if e["status"] == "completed"]
        self.assertEqual(1, len(set(events)))
        self.assertEqual(0, self.state.pending_count())

    def test_reconnect_delay_is_bounded_even_after_long_outage(self):
        self.assertLessEqual(reconnect_delay(self.config, 100000), self.config.reconnect_max_seconds)

    def test_execution_keeps_heartbeating_with_current_execution_and_phase(self):
        seen = threading.Event()
        original_heartbeat = self.client.heartbeat

        def heartbeat(payload):
            result = original_heartbeat(payload)
            if payload.get("active_execution_id") == "execution-1" and payload.get("phase") == "submitting":
                seen.set()
            return result

        class WaitingExecutor(FakeExecutor):
            def execute(inner, task, path):
                inner.calls += 1
                if not seen.wait(2):
                    raise AssertionError("heartbeat did not continue during execution")
                return "completed", "simulated"

        self.agent.config = replace(self.config, heartbeat_seconds=.01)
        self.agent.executor = WaitingExecutor()
        self.client.heartbeat = heartbeat
        self.agent.start()
        self.agent.start_heartbeat()
        try:
            self.agent.process(make_task())
        finally:
            self.agent.stop()
        self.assertTrue(seen.is_set())
        self.assertEqual(1, self.agent.executor.calls)

    def test_local_pdf_cleanup_keeps_deduplication_and_outbox_history(self):
        self.agent.process(make_task())
        document = self.directory / (hashlib.sha256(b"execution-1").hexdigest() + ".pdf")
        future = datetime.now(timezone.utc) + timedelta(hours=25)
        self.assertEqual(1, self.state.cleanup_documents(24, future))
        self.assertFalse(document.exists())
        self.assertIsNotNone(self.state.execution("execution-1"))
        self.assertEqual(2, self.state.db.execute("SELECT COUNT(*) FROM outbox").fetchone()[0])
        self.agent.process(make_task())
        self.assertEqual(1, self.executor.calls)

    def test_pending_outbox_blocks_pdf_cleanup_even_if_server_terminal(self):
        self.client.reject_completed = True
        with self.assertRaises(RuntimeError):
            self.agent.process(make_task())
        self.state.apply_server_statuses({"execution-1": "completed"})
        future = datetime.now(timezone.utc) + timedelta(days=100)
        self.assertEqual(0, self.state.cleanup_documents(0, future))

    def test_submitted_pdf_waits_for_explicit_server_manual_resolution(self):
        self.agent.executor = FakeExecutor(status="submitted")
        self.agent.config = replace(self.config, mode="windows")
        self.agent.process(make_task())
        future = datetime.now(timezone.utc) + timedelta(days=100)
        self.assertEqual(0, self.state.cleanup_documents(0, future))
        self.client.server_statuses = {"execution-1": "completed"}
        self.agent.heartbeat()
        self.agent.maintain()
        self.assertEqual("completed", self.state.execution("execution-1")["server_status"])
        self.assertEqual(1, self.state.cleanup_documents(24, future))

    def test_unknown_execution_is_not_deleted_without_server_confirmation(self):
        self.executor.exception = RuntimeError("unknown submission")
        self.agent.process(make_task())
        self.assertEqual(0, self.state.cleanup_documents(0, datetime.now(timezone.utc) + timedelta(days=100)))

    def test_repeated_same_server_status_does_not_extend_retention_forever(self):
        self.agent.process(make_task())
        original = self.state.execution("execution-1")["server_confirmed_at"]
        self.state.apply_server_statuses({"execution-1": "completed"})
        self.assertEqual(original, self.state.execution("execution-1")["server_confirmed_at"])

    def test_cleanup_only_removes_owned_partial_names_not_unknown_pdf(self):
        partial = self.directory / ("a" * 64 + ".part")
        unrelated = self.directory / "notes.part"
        orphan_pdf = self.directory / ("b" * 64 + ".pdf")
        for path in (partial, unrelated, orphan_pdf):
            path.write_bytes(b"unfinished")
        self.assertEqual(1, self.state.cleanup_partial_downloads())
        self.assertFalse(partial.exists())
        self.assertTrue(unrelated.exists())
        self.assertTrue(orphan_pdf.exists())

    def test_server_retention_is_applied_unless_local_override_is_explicit(self):
        self.client.retention_hours = 6
        self.agent.heartbeat()
        self.assertEqual(6, self.agent.retention_hours)
        override = Agent(replace(self.config, retention_override=True, retention_hours=48), self.state, self.client, self.executor)
        override.heartbeat()
        self.assertEqual(48, override.retention_hours)

    def test_reprint_new_task_id_can_execute_but_old_task_new_execution_cannot(self):
        self.agent.process(make_task())
        self.agent.process(make_task(id="reprint-order-1", execution_id="reprint-execution-1", parent_order_id="order-1"))
        self.agent.process(make_task(execution_id="illegal-old-order-retry"))
        self.assertEqual(2, self.executor.calls)
        self.assertEqual("needs_confirmation", self.state.execution("illegal-old-order-retry")["phase"])

    def test_transient_download_can_retry_before_any_print_attempt(self):
        download = self.client.download
        counter = 0

        def intermittent(task, target):
            nonlocal counter
            counter += 1
            if counter == 1:
                raise RetryableApiError("temporary offline")
            return download(task, target)

        with patch.object(self.client, "download", side_effect=intermittent) as attempts, \
                patch.object(self.agent._stop, "wait", return_value=False):
            self.agent.process(make_task())
        self.assertEqual(2, attempts.call_count)
        self.assertEqual(1, self.executor.calls)
        self.assertEqual("completed", self.state.execution("execution-1")["phase"])

    def test_download_retries_are_bounded_and_never_become_print_retries(self):
        with patch.object(self.client, "download", side_effect=RetryableApiError("temporary offline")) as attempts, \
                patch.object(self.agent._stop, "wait", return_value=False):
            self.agent.process(make_task())
        self.assertEqual(3, attempts.call_count)
        self.assertEqual(0, self.executor.calls)
        self.assertEqual("failed", self.state.execution("execution-1")["phase"])

    def test_disk_or_integrity_failure_is_not_retried_as_network_error(self):
        with patch.object(self.client, "download", side_effect=ValueError("hash mismatch")) as attempts:
            self.agent.process(make_task())
        self.assertEqual(1, attempts.call_count)
        self.assertEqual(0, self.executor.calls)

    def test_startup_reclaims_partial_before_opening_potentially_full_disk_database(self):
        partial = self.directory / ("a" * 64 + ".part")
        partial.write_bytes(b"incomplete download")

        def cannot_open_database(*args):
            self.assertFalse(partial.exists())
            raise RuntimeError("simulated remaining disk failure")

        with patch("agent.campus_print_agent.Config.from_env", return_value=self.config), \
                patch("agent.campus_print_agent.State", side_effect=cannot_open_database):
            self.assertEqual(1, agent_main(["--once"]))


if __name__ == "__main__":
    unittest.main()
