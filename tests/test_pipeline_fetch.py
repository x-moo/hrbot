import concurrent.futures
from contextlib import redirect_stdout
import io
import sys
import tempfile
import unittest
from pathlib import Path
from subprocess import CompletedProcess
from threading import Event
from types import SimpleNamespace
from unittest.mock import call, patch

from pipeline import by_label, common, feed_dump, scrape_pages, sitemap_posts

ROOT = Path(__file__).resolve().parents[1]
CACHE = ROOT / '.cache'
CACHE.mkdir(exist_ok=True)


class FetchTests(unittest.TestCase):
    def test_text_fetches_share_http_helper_and_keep_feed_retry_budget(self):
        for module, timeout in ((sitemap_posts, 60), (by_label, 60), (feed_dump, 90)):
            with self.subTest(module=module.__name__):
                with patch.object(common, 'fetch_text', create=True, return_value='body') as get, \
                     patch('urllib.request.urlopen', return_value=io.BytesIO(b'body')):
                    self.assertEqual(module.fetch('https://site.invalid'), 'body')
                    get.assert_called_once_with('https://site.invalid', timeout=timeout)

        with patch.object(common, 'fetch_text', create=True,
                          side_effect=[OSError('offline'), 'fresh']) as get, \
             patch('urllib.request.urlopen', return_value=io.BytesIO(b'fresh')), \
             patch.object(feed_dump.time, 'sleep') as sleep:
            self.assertEqual(feed_dump.fetch('https://site.invalid', timeout=12, tries=2), 'fresh')
        self.assertEqual(get.call_args_list, [call('https://site.invalid', timeout=12)] * 2)
        sleep.assert_called_once_with(3)

    def test_shared_text_fetch_preserves_request_and_decode_behavior(self):
        self.assertTrue(callable(getattr(common, 'fetch_text', None)), 'missing common.fetch_text')
        with patch('urllib.request.urlopen', return_value=io.BytesIO(b'hello \xc3\xa9\xff')) as get:
            self.assertEqual(common.fetch_text('https://site.invalid', timeout=17), 'hello é')
        request = get.call_args.args[0]
        self.assertEqual(request.full_url, 'https://site.invalid')
        self.assertEqual(request.get_header('User-agent'), 'Mozilla/5.0')
        self.assertEqual(get.call_args.kwargs, {'timeout': 17})

    def test_feed_exhaustion_sleeps_only_between_attempts(self):
        for tries, delays in ((1, []), (3, [call(3), call(7)])):
            with self.subTest(tries=tries), \
                 patch.object(common, 'fetch_text', side_effect=OSError('offline')) as get, \
                 patch.object(feed_dump.time, 'sleep') as sleep:
                with self.assertRaisesRegex(RuntimeError,
                        rf'fetch failed after {tries} tries: https://site.invalid \(offline\)'):
                    feed_dump.fetch('https://site.invalid', timeout=19, tries=tries)
                self.assertEqual(get.call_args_list,
                                 [call('https://site.invalid', timeout=19)] * tries)
                self.assertEqual(sleep.call_args_list, delays)

    def test_page_exhaustion_sleeps_only_between_attempts(self):
        for tries, delays in ((1, []), (3, [call(3), call(8)])):
            with self.subTest(tries=tries), \
                 patch.object(scrape_pages.subprocess, 'run',
                    return_value=CompletedProcess([], 0, stdout='503', stderr='')) as run, \
                 patch.object(scrape_pages.time, 'sleep') as sleep:
                self.assertEqual(scrape_pages.fetch_page('https://site.invalid', timeout=19,
                                                        tries=tries), ('503', ''))
                self.assertEqual(run.call_count, tries)
                self.assertEqual(sleep.call_args_list, delays)
                for attempt in run.call_args_list:
                    cmd = attempt.args[0]
                    self.assertEqual(cmd[cmd.index('--max-time') + 1], '19')
                    self.assertEqual(cmd[-2:], ['--', 'https://site.invalid'])
                    self.assertEqual(attempt.kwargs,
                                     {'capture_output': True, 'text': True, 'timeout': 49})

    def test_sweep_bounds_pending_results_and_keeps_order(self):
        executors = []

        class RecordingExecutor(concurrent.futures.ThreadPoolExecutor):
            def __init__(self, **kwargs):
                super().__init__(**kwargs)
                self.submitted = self.delivered = self.peak_pending = 0
                self.workers = kwargs['max_workers']
                executors.append(self)

            def submit(self, fn, /, *args, **kwargs):
                self.submitted += 1
                self.peak_pending = max(self.peak_pending, self.submitted - self.delivered)
                return super().submit(fn, *args, **kwargs)

            def map(self, fn, *iterables, **kwargs):
                for result in super().map(fn, *iterables, **kwargs):
                    self.delivered += 1
                    yield result

        with tempfile.TemporaryDirectory(dir=CACHE) as directory:
            base = Path(directory)
            posts = [f'https://site.invalid/2026/11/{i}.html' for i in range(3000)]
            post_list = base / 'posts.txt'
            post_list.write_text('\n'.join(posts) + '\n')
            output = base / 'media.tsv'
            existing = f'https://media.invalid/done.mp3\t{posts[0]}\n'
            output.write_text(existing)
            expected = existing
            fixtures = {}
            for i, url in enumerate(posts[1:], 1):
                if i % 4 == 0:
                    media = [f'https://media.invalid/{i}.mp3', f'https://media.invalid/{i}.mp4']
                    body = ' '.join(media)
                    status = '200'
                elif i % 4 == 1:
                    media, status, body = [], '200', '<p>No media</p>'
                elif i % 4 == 2:
                    media, status, body = [], '503', ''
                else:
                    media = [f'https://media.invalid/{i}.m4a?x=1&y=2']
                    status, body = '200', ' '.join(media * 2)
                fixtures[url] = status, body
                expected += ''.join(f'{item}\t{url}\n' for item in media)
            second_finished = Event()

            def fetch(url, tries):
                self.assertEqual(tries, 3)
                if url == posts[3]:
                    self.assertTrue(second_finished.wait(5), 'six workers must remain concurrent')
                elif url == posts[4]:
                    second_finished.set()
                return fixtures[url]

            with patch.object(scrape_pages.cf, 'ThreadPoolExecutor', RecordingExecutor), \
                 patch.object(scrape_pages, 'fetch_page', side_effect=fetch) as get, \
                 redirect_stdout(io.StringIO()):
                scrape_pages.cmd_sweep(SimpleNamespace(list=str(post_list), out=str(output), jobs=6))
            self.assertEqual(output.read_text(), expected)
            self.assertEqual(get.call_count, len(posts) - 1)
            self.assertEqual(len(executors), 1)
            executor = executors[0]
            self.assertEqual(executor.workers, 6)
            self.assertEqual(executor.submitted, len(posts) - 1)
            self.assertEqual(executor.delivered, executor.submitted)
            self.assertLessEqual(executor.peak_pending, 12,
                                 'completed/queued futures must stay bounded, not just worker threads')

    def test_bad_sitemap_keeps_existing_post_list(self):
        with tempfile.TemporaryDirectory(dir=CACHE) as tmp:
            out = Path(tmp) / 'posts.txt'
            out.write_text('last good sitemap\n')
            with patch.object(sys, 'argv', ['sitemap', '-o', str(out)]), \
                 patch.object(sitemap_posts, 'fetch', return_value='<html>maintenance</html>'):
                with self.assertRaises(SystemExit):
                    sitemap_posts.main()
            self.assertEqual(out.read_text(), 'last good sitemap\n')

    def test_partial_curl_transfer_is_not_used(self):
        def short_transfer(cmd, **kwargs):
            Path(cmd[cmd.index('-o') + 1]).write_text('https://example.test/audio.mp3')
            return CompletedProcess(cmd, 18, stdout='200', stderr='')
        with patch.object(scrape_pages.subprocess, 'run', side_effect=short_transfer), \
             patch.object(scrape_pages.time, 'sleep'):
            status, body = scrape_pages.fetch_page('https://example.test/', tries=1)
        self.assertNotEqual(status, '200')
        self.assertEqual(body, '')
