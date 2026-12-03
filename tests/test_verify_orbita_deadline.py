import unittest

from tools.verify_orbita_deadline import removed_runner


class DeadlineReceiptTests(unittest.TestCase):
    def test_requires_start_and_removal_of_same_runner(self):
        name = 'setupai-orbita-offline-' + 'f' * 32
        cid = 'a' * 64

        def event(action, identity=cid):
            return dict(Action=action, Actor=dict(ID=identity, Attributes=dict(name=name, exitCode='137')))

        events = [event(action) for action in ('create', 'start', 'die', 'destroy')]
        self.assertEqual(removed_runner(events, name, [], 0.5), cid)
        natural_exit = [*events[:2], dict(Action='die', Actor=dict(ID=cid, Attributes=dict(name=name, exitCode='0'))), events[3]]
        for incomplete, present in [(natural_exit, []), (events[1:], []), (events[:-1], []), (events[::-1], []),
                                    ([*events[:-1], event('destroy', 'b' * 64)], []),
                                    (events, [cid]), (events + events, [])]:
            with self.subTest(incomplete=incomplete, present=present), self.assertRaises(ValueError):
                removed_runner(incomplete, name, present, 0.5)
        for delay in (-1, 75):
            with self.subTest(delay=delay), self.assertRaises(ValueError):
                removed_runner(events, name, [], delay)
