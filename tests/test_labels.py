"""Label exports honor configuration and propagate failures."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from pipeline import by_label

ROOT = Path(__file__).resolve().parents[1]
(ROOT / ".cache").mkdir(exist_ok=True)


class LabelTests(unittest.TestCase):
    def test_module_default_output_is_root_relative(self):
        for command, args in [('dump', ['Group', '--feeds', 'work/feeds']),
                              ('summary', [])]:
            with self.subTest(command=command), \
                 patch.object(sys, 'argv', ['by_label', command, *args]), \
                 patch.object(by_label, f'cmd_{command}') as run:
                by_label.main()
                self.assertEqual(run.call_args.args[0].out, 'haramain/labels')

    def test_group_launcher_uses_module_from_root_with_current_paths(self):
        from pipeline.by_label import slug
        with tempfile.TemporaryDirectory(dir=ROOT / '.cache') as directory:
            base = Path(directory)
            shutil.copytree(ROOT / 'pipeline', base / 'pipeline',
                            ignore=shutil.ignore_patterns('__pycache__'))
            work = base / 'work'
            for name in ('feeds', 'feeds2'):
                (work / name).mkdir(parents=True)
            post = 'https://site.invalid/2026/11/test.html'
            menu = {'Group': [{'label': 'Example', 'search_url': 'https://site.invalid/label'}]}
            (work / 'menu.json').write_text(json.dumps(menu))
            (work / 'feeds/one.xml').write_text(
                f'<rss><item><link>{post}</link><category>Example</category>'
                '<description>https://media.invalid/one.mp3</description></item></rss>')
            (work / 'feeds2/two.xml').write_text(
                f'<rss><item><link>{post}</link><category>Example</category>'
                '<description>https://media.invalid/two.mp4</description></item></rss>')
            (work / 'page_media.tsv').write_text(f'https://media.invalid/three.mp3\t{post}\n')
            bin_dir = base / 'bin'
            bin_dir.mkdir()
            python = bin_dir / 'python3'
            log = base / 'commands.jsonl'
            python.write_text(
                f'#!{sys.executable}\n'
                'import json, os, sys\n'
                'with open(os.environ["COMMAND_LOG"], "a") as stream:\n'
                '    stream.write(json.dumps([os.getcwd(), sys.argv[1:]]) + "\\n")\n'
                f'os.execv({sys.executable!r}, [{sys.executable!r}, *sys.argv[1:]])\n')
            python.chmod(0o755)
            output = base / 'label-export'
            env = {key: value for key, value in os.environ.items()
                   if key not in ('MENU', 'OUT', 'FEED1', 'FEED2', 'PAGE_TSV')}
            result = subprocess.run(
                ['bash', str(base / 'pipeline/dump_all_groups.sh')], cwd=ROOT,
                env={**env, 'PATH': f'{bin_dir}:{os.environ["PATH"]}',
                     'PYTHONPATH': '', 'COMMAND_LOG': str(log),
                     'OUT': str(output), 'DUMP': str(base / 'not-labels')},
                capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            commands = [json.loads(line) for line in log.read_text().splitlines()]
            self.assertEqual(commands, [
                [str(base), ['-', str(work / 'menu.json')]],
                [str(base), ['-m', 'pipeline.by_label', 'dump', 'Group',
                             '--menu', str(work / 'menu.json'),
                             '--feeds', str(work / 'feeds'), '--feeds', str(work / 'feeds2'),
                             '--page-tsv', str(work / 'page_media.tsv'), '--out', str(output)]],
            ])
            self.assertEqual(
                (output / slug('Group') / slug('Example') / 'media_urls.txt').read_text(),
                'https://media.invalid/one.mp3\nhttps://media.invalid/three.mp3\n'
                'https://media.invalid/two.mp4\n')
            self.assertFalse((base / 'not-labels').exists())
            self.assertFalse(list(base.rglob('.groups.*')))

    def test_custom_menu_and_failed_group(self):
        with tempfile.TemporaryDirectory(dir=ROOT / '.cache') as directory:
            base = Path(directory)
            menu = base / 'menu.json'
            menu.write_text('{"Group": [{"label": "Example", "search_url": "https://example.invalid"}]}')
            # A file where a directory is needed forces a real export failure.
            output = base / 'output'
            output.write_text('occupied')
            result = subprocess.run(['bash', str(ROOT / 'pipeline/dump_all_groups.sh')],
                env={**os.environ, 'MENU': str(menu), 'OUT': str(output),
                     'FEED1': str(base / 'feeds'), 'FEED2': str(base / 'feeds2')},
                capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('groups=1 failed=1', result.stdout)
            self.assertFalse(list(ROOT.glob('.groups.*')))
