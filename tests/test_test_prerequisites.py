from contextlib import redirect_stdout
from io import StringIO
import unittest
from unittest.mock import patch

from tools.check_test_prerequisites import main


class PrerequisiteChecks(unittest.TestCase):
    def test_missing_git_fails_before_the_suite(self):
        output = StringIO()
        with patch('tools.check_test_prerequisites.shutil.which', return_value=None), redirect_stdout(output):
            self.assertTrue(main())
        self.assertIn('Git required', output.getvalue())

    def test_subprocess_permission_error_is_a_diagnostic_not_traceback(self):
        output = StringIO()
        with patch('tools.check_test_prerequisites.shutil.which', return_value='git'), \
                patch('tools.check_test_prerequisites.subprocess.run', side_effect=PermissionError('private')), \
                redirect_stdout(output):
            self.assertTrue(main())
        self.assertIn('cannot execute', output.getvalue())
        self.assertNotIn('private', output.getvalue())


if __name__ == '__main__':
    unittest.main()
