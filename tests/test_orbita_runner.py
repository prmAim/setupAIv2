"""Bundle and runner admission checks; real containers have a separate probe."""
import unittest
from tools.orbita_runner import IT_RUNNER_IMAGE, run
from tools.project_gate import tree_id
from tools.verify_orbita_postgres import check_it_coverage


class RunnerTests(unittest.TestCase):
    def test_ci_watcher_tree_admits_only_full_it_commands(self):
        from tools.orbita_runner import CAPITAL_COMMANDS, COMMANDS, reviewed_it_run

        tree = '6ffc0803ef6c850cb04cdfd6d8c43af99f629ec8'
        self.assertTrue(reviewed_it_run(tree, COMMANDS))
        self.assertFalse(reviewed_it_run(tree, CAPITAL_COMMANDS))
        self.assertFalse(reviewed_it_run(tree, COMMANDS[:-1]))
        self.assertFalse(reviewed_it_run(tree[:-1] + '0', COMMANDS))

    def test_successful_neighbour_does_not_cover_missing_postgres_it(self):
        files = ['backend/src/test/java/ru/orbita/ReadIT.java',
                 'backend/src/test/java/ru/orbita/RestoreIT.java']
        result = dict(status='passed', stages=[dict(test_reports=[
            dict(kind='failsafe-reports', name='TEST-ru.orbita.ReadIT.xml')])])
        checked = check_it_coverage(result, files)
        self.assertEqual(checked['status'], 'failed')
        self.assertEqual(checked['missing_it_classes'], ['ru.orbita.RestoreIT'])

    def test_testcontainers_rejects_unreviewed_tree_before_docker(self):
        with self.assertRaisesRegex(ValueError, 'reviewed baseline'):
            run({'a.py': b'x'}, {'a.py': '100644'}, IT_RUNNER_IMAGE,
                docker='must-not-run', it_network='orbita-it-' + '1' * 32)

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
