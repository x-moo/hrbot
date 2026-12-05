import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from bot import app
from bot.jobs import JobState
from leech import downloader

ROOT = Path(__file__).resolve().parents[1]
CACHE = ROOT / '.cache'
CACHE.mkdir(exist_ok=True)


class ArchiveDownloadBoundaryTests(unittest.TestCase):
    def test_archive_download_executes_in_untrusted_context(self):
        import leech.cli as cli
        from test_download_service import HeldExecutor
        observed = []
        def run_leech(*args, **kwargs):
            observed.append((args[0], downloader._UNTRUSTED.get()))
            return []
        with tempfile.TemporaryDirectory(dir=CACHE) as directory, \
             patch.object(app, 'HERE', Path(directory)), \
             patch.object(app, '_DOWNLOAD_SERVICE', None), \
             patch.object(app, '_DOWNLOADS', {}), \
             patch.object(app, '_LEECH_EXECUTOR', HeldExecutor()) as executor, \
             patch.object(app, 'tg_call', return_value={'message_id': 1}), \
             patch.object(app, 'send'), patch.object(app, 'send_long'), \
             patch.dict('os.environ', {'DOWNLOAD_DIR': '', 'LEECH_QUEUE_SIZE': '2'}), \
             patch.object(cli, 'run_leech_sync', side_effect=run_leech):
            url = 'http://127.0.0.1/'
            key = app._remember_downloads([{'url': url, 'fname': 'recording.mp3'}], 1)[0]
            app._handle_callback({'id': 'tap', 'data': 'get:' + key, 'message': {
                'message_id': 1, 'chat': {'id': 1}}}, Mock(), 'test')
            executor.run_next()
            job = app._download_service().registry.get(1, chat=1)
            self.assertIs(job.state, JobState.SUCCEEDED)
            self.assertTrue(job.finalized)
        self.assertEqual(observed, [(url, True)])
        self.assertFalse(downloader._UNTRUSTED.get())


if __name__ == '__main__':
    unittest.main()
