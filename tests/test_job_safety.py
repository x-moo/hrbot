"""Resource and cleanup regressions for background downloads."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from bot.downloads import DownloadService
from bot.jobs import JobRegistry, JobState
from config import Settings


class JobSafetyTests(unittest.TestCase):
    def setUp(self):
        settings = Settings.from_env({'LEECH_QUEUE_SIZE': '2'})
        self.registry = JobRegistry(capacity=settings.queue_size)
        self.api = Mock(return_value={'message_id': 1})
        self.notify = Mock()
        self.executor = Mock()
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.service = DownloadService(
            registry=self.registry, executor=lambda: self.executor,
            api=self.api, notify=self.notify, root=lambda: Path(self.temp.name))
        environment = patch.dict('os.environ', {'DOWNLOAD_DIR': ''})
        environment.start()
        self.addCleanup(environment.stop)

    def start(self, chat, url):
        return self.service.start('test', chat, url, None, None, None, False, False)

    def test_workers_get_unique_directories(self):
        from leech import cli
        paths = []
        def leech(*args, **kwargs):
            paths.append(kwargs['target_dir'])
            return []
        with patch.object(cli, 'run_leech_sync', side_effect=leech):
            for _ in range(2):
                job = self.registry.add(token='test', chat=1, url='https://example/a')
                self.service.run(job)
                self.assertIs(job.state, JobState.SUCCEEDED)
        self.assertNotEqual(paths[0], paths[1])
        self.assertTrue(all(Path(path).parent == Path(self.temp.name) / 'downloads'
                            for path in paths))
        self.assertFalse(any(Path(path).exists() for path in paths))

    def test_notification_failure_releases_slot(self):
        job = self.registry.add(token='test', chat=1, url='https://example/a')
        job.error, job.message_id = 'RuntimeError', 1
        self.registry.complete(job, JobState.FAILED)
        self.notify.side_effect = RuntimeError('offline')
        self.service.finish(job)
        self.service.finish(job)
        self.assertEqual(self.registry.counts(), {})
        self.assertTrue(job.finalized)
        self.notify.assert_called_once()
        self.api.assert_called_once_with('test', 'deleteMessage', {
            'chat_id': 1, 'message_id': 1}, tries=0)

    def test_queue_has_global_limit(self):
        self.assertTrue(self.start(1, 'https://example/a')[1])
        self.assertTrue(self.start(2, 'https://example/b')[1])
        self.assertFalse(self.start(3, 'https://example/c')[1])
        self.assertEqual(self.registry.counts(), {'queued': 2})
        self.assertEqual(self.executor.submit.call_count, 2)

    def test_duplicate_request_rejected(self):
        self.assertTrue(self.start(1, 'https://example/a')[1])
        self.assertFalse(self.start(1, 'https://example/a')[1])
        self.assertEqual(self.registry.counts(), {'queued': 1})
        self.executor.submit.assert_called_once()
