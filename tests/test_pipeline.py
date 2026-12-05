"""Exercise the complete offline dump build and module entry points."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
(ROOT / ".cache").mkdir(exist_ok=True)


class PipelineTests(unittest.TestCase):
    def test_modules_have_offline_help(self):
        for module in ('sitemap_posts', 'feed_dump', 'scrape_pages', 'build_dump',
                       'check_links', 'by_label'):
            with self.subTest(module=module):
                result = subprocess.run(
                    [sys.executable, '-m', f'pipeline.{module}', '--help'],
                    cwd=ROOT, env={**os.environ, 'PYTHONPATH': ''},
                    capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn('usage:', result.stdout)

    def test_imports_do_not_change_module_search_path(self):
        result = subprocess.run(
            [sys.executable, '-c',
             'import sys; before = sys.path.copy(); '
             'from pipeline import build_dump, by_label, check_links, '
             'feed_dump, scrape_pages, sitemap_posts; '
             'assert sys.path == before, (before, sys.path)'],
            cwd=ROOT, env={**os.environ, 'PYTHONPATH': ''},
            capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_launcher_uses_modules_from_root_for_every_stage(self):
        with tempfile.TemporaryDirectory(dir=ROOT / '.cache') as directory:
            base = Path(directory)
            work = base / 'work'
            for name in ('feeds', 'feeds2'):
                (work / name).mkdir(parents=True)
            (work / 'page_media.tsv').touch()
            log = base / 'commands.jsonl'
            python = base / 'python'
            python.write_text(
                f'#!{sys.executable}\n'
                'import json, os, sys\n'
                'with open(os.environ["COMMAND_LOG"], "a") as stream:\n'
                '    stream.write(json.dumps([os.getcwd(), sys.argv[1:]]) + "\\n")\n')
            python.chmod(0o755)
            work_arg = str(work)
            dump_arg = str(base / 'dump')
            site = 'https://site.invalid'
            env = {**os.environ, 'PYTHON': str(python), 'WORK': work_arg,
                   'DUMP': dump_arg, 'OUT': str(base / 'not-the-dump'),
                   'SITE': site, 'COMMAND_LOG': str(log)}
            for stage in ('all', 'scrape'):
                result = subprocess.run(
                    ['bash', str(ROOT / 'pipeline/run.sh'), stage],
                    cwd=base, env=env, capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stderr)
            posts = f'{work_arg}/posts.txt'
            feeds = f'{work_arg}/feeds'
            pages = f'{work_arg}/page_media.tsv'
            expected = [
                ['-m', 'pipeline.sitemap_posts', '--site', site, '-o', posts],
                ['-m', 'pipeline.feed_dump', 'global', '-d', feeds, '--site', site],
                ['-m', 'pipeline.feed_dump', 'fill', '-d', feeds, '--site', site,
                 '--posts', posts, '-j', '4'],
                ['-m', 'pipeline.scrape_pages', 'sweep', posts, '-o', pages, '-j', '6'],
                ['-m', 'pipeline.scrape_pages', 'residue', posts, '-o', pages,
                 '--empty-out', f'{work_arg}/posts_without_media.txt',
                 '--unfetchable-out', f'{work_arg}/posts_unfetchable.txt'],
                ['-m', 'pipeline.build_dump', '--posts', posts, '--feeds', feeds,
                 '--feeds', f'{work_arg}/feeds2', '--page-tsv', pages,
                 '--out', dump_arg, '--site', site],
                ['-m', 'pipeline.check_links', dump_arg, '--hist'],
                ['-m', 'pipeline.check_links', dump_arg, '-n', '120'],
                ['-m', 'pipeline.scrape_pages', 'probe', posts, '-n', '30'],
            ]
            self.assertEqual([json.loads(line) for line in log.read_text().splitlines()],
                             [[str(ROOT), args] for args in expected])

    def test_build_from_workspace(self):
        with tempfile.TemporaryDirectory(dir=ROOT / '.cache') as directory:
            base = Path(directory)
            work = base / 'work'
            feeds = work / 'feeds'
            feeds.mkdir(parents=True)
            post = 'https://archive.example/2026/10/fajr-3rd-october.html'
            (work / 'posts.txt').write_text(post + '\n')
            (feeds / 'batch.xml').write_text(
                '<rss><item><link>' + post + '</link><description>'
                'https://media.example/fajr.mp3 '
                '&lt;iframe src="https://www.youtube.com/embed/abcdefghijk"&gt;'
                '</description></item></rss>')
            output = base / 'dump'
            result = subprocess.run(['bash', str(ROOT / 'pipeline/run.sh'), 'build'],
                cwd=base, env={**os.environ, 'WORK': str(work), 'DUMP': str(output)},
                capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual((output / 'index/all_audio_urls.txt').read_text(),
                             'https://media.example/fajr.mp3\n')
            self.assertEqual(
                (output / 'csv/videos.csv').read_text(),
                'source_post,video_url\n'
                f'"{post}","https://www.youtube.com/watch?v=abcdefghijk"\n')


if __name__ == '__main__':
    unittest.main()
