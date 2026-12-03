import unittest

from tools.verify_orbita_deadline import removed_runner


class DeadlineReceiptTests(unittest.TestCase):
    def test_requires_start_and_removal_of_same_runner(self):
        name = 'setupai-orbita-offline-' + 'f' * 32
        cid = 'a' * 64

        def event(action, identity=cid):
            return dict(Action=action, Actor=dict(ID=identity, Attributes=dict(name=name)))

        events = [event(action) for action in ('create', 'start', 'die', 'destroy')]
        self.assertEqual(removed_runner(events, name, []), cid)
        for incomplete, present in [(events[1:], []), (events[:-1], []), (events[::-1], []),
                                    ([*events[:-1], event('destroy', 'b' * 64)], []),
                                    (events, [cid]), (events + events, [])]:
            with self.subTest(incomplete=incomplete, present=present), self.assertRaises(ValueError):
                removed_runner(incomplete, name, present)
