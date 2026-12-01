import tempfile
import unittest
from pathlib import Path

from tools.check_repository_docs import check


class DocumentationChecks(unittest.TestCase):
    def run_check(self, text, files=None):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            entries = {'docs/start.md': text, **(files or {})}
            for name, value in entries.items():
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(value, encoding='utf-8')
            return check(root, entries)

    def test_missing_target_fails_and_existing_relative_target_passes(self):
        text = '[guide](guide.md#part)'
        self.assertTrue(self.run_check(text))
        self.assertEqual(self.run_check(text, {'docs/guide.md': '# Part'}), [])

    def test_code_external_and_host_links_do_not_require_local_files(self):
        text = '```md\n[x](missing.md)\n```\n`[x](missing.md)`\n[x](https://example.com)\n[x](C:/local.md)'
        self.assertEqual(self.run_check(text), [])

    def test_reference_and_encoded_space_targets_are_checked(self):
        self.assertTrue(self.run_check('[ref]: missing.md'))
        self.assertEqual(self.run_check('[x](some%20file.md)\n[y]: <some file.md>',
                                       {'docs/some file.md': 'ok'}), [])

    def test_external_traversal_is_rejected(self):
        self.assertTrue(self.run_check('[x](../../outside.md)'))

    def test_repository_root_and_tracked_directories_are_valid(self):
        self.assertEqual(self.run_check('[root](../)\n[docs](./)'), [])

    def test_indented_code_marker_does_not_hide_following_links(self):
        self.assertTrue(self.run_check('    ```\n\n[broken](missing.md)\n'))

    def test_fence_closer_requires_empty_trailing_text(self):
        self.assertEqual(self.run_check('```\n```not-a-closer\n[x](missing.md)\n```'), [])

    def test_invalid_json_evidence_fails(self):
        for value in ('{', '{"value": NaN}'):
            with self.subTest(value=value):
                self.assertTrue(self.run_check('', {'docs/validation/result.json': value}))
        self.assertEqual(self.run_check('', {'docs/validation/result.json': '{"status":"not_run"}'}), [])


if __name__ == '__main__':
    unittest.main()
