"""Bundle and runner admission checks; real containers have a separate probe."""
import unittest
from tools.orbita_runner import run
from tools.project_gate import tree_id


class RunnerTests(unittest.TestCase):
    def test_unpinned_image_and_incomplete_modes_never_start(self):
        with self.assertRaises(ValueError):
            run({'a.py': b'x'}, {'a.py': '100644'}, 'image:latest')
        with self.assertRaises(ValueError):
            run({'a.py': b'x'}, {}, 'sha256:' + 'a' * 64)

    def test_executable_mode_changes_tested_tree(self):
        files = {'mvnw': b'echo test\n'}
        self.assertNotEqual(tree_id(files), tree_id(files, {'mvnw': '100755'}))
        with self.assertRaises(ValueError):
            tree_id(files, {'mvnw': '120000'})

    def test_traversal_and_conflicting_paths_are_rejected(self):
        for files in ({'../a': b'x'}, {'a': b'x', 'a/b': b'y'}):
            with self.assertRaises(ValueError):
                tree_id(files)


if __name__ == '__main__':
    unittest.main()
