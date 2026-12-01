"""Durable controller seam, including unknown effects; no live adapters."""
from pathlib import Path
import tempfile
import unittest

from tools.cycle_recovery import Recovery
from tools.engineering_resume import EngineeringCheckpoint


class EngineeringResumeTests(unittest.TestCase):
    def test_confirmed_phase_survives_new_controller_without_repeating_tool(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'state.sqlite'
            binding = dict(goal={'criteria': ['fixture']}, profile='p1', bundle='b1')
            calls = []

            def effect():
                calls.append('tool')
                return dict(role='plan', result='approved plan')

            first = EngineeringCheckpoint(Recovery(path), 'run', binding)
            result = first.perform('plan:0', dict(skill='tdd'), effect)
            fresh = EngineeringCheckpoint(Recovery(path), 'run', binding)
            self.assertEqual(fresh.perform('plan:0', dict(skill='tdd'), effect), result)
            self.assertEqual(calls, ['tool'])
            self.assertEqual(fresh.state['binding'], binding)

    def test_unknown_effect_is_preserved_and_never_repeated(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'state.sqlite'
            calls = []

            def lost_receipt():
                calls.append('write')
                raise ConnectionError('lost result')

            checkpoint = EngineeringCheckpoint(Recovery(path), 'run', {'goal': 'fixture'})
            with self.assertRaises(ConnectionError):
                checkpoint.perform('implement:0', {'skill': 'implement'}, lost_receipt)
            fresh = EngineeringCheckpoint(Recovery(path), 'run', {'goal': 'fixture'})
            with self.assertRaisesRegex(ValueError, 'phase_unconfirmed'):
                fresh.perform('implement:0', {'skill': 'implement'}, lost_receipt)
            self.assertEqual(calls, ['write'])
            self.assertEqual(fresh.state['stop_reason'], 'phase_unconfirmed')

    def test_changed_binding_revokes_admission_but_preserves_records(self):
        for key in ('goal', 'profile', 'bundle'):
            with self.subTest(key=key), tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / 'state.sqlite'
                binding = dict(goal='g1', profile='p1', bundle='b1')
                first = EngineeringCheckpoint(Recovery(path), 'run', binding)
                first.perform('plan:0', {}, lambda: {'result': 'kept'})
                with self.assertRaisesRegex(ValueError, 'binding_changed'):
                    EngineeringCheckpoint(Recovery(path), 'run', binding | {key: 'changed'})
                saved = Recovery(path).progress('engineering:run')
                self.assertEqual(saved['records']['plan:0']['result'], {'result': 'kept'})
                self.assertEqual(saved['binding'], binding)
                self.assertEqual(saved['stop_reason'], 'binding_changed')

    def test_unknown_checkpoint_version_is_not_reset(self):
        with tempfile.TemporaryDirectory() as tmp:
            recovery = Recovery(Path(tmp) / 'state.sqlite')
            original = dict(schema=99, binding={'goal': 'g1'}, records={'receipt': 'keep'},
                            next_action='continue', stop_reason=None)
            recovery.progress('engineering:run', original)
            with self.assertRaisesRegex(ValueError, 'unsupported_checkpoint_version'):
                EngineeringCheckpoint(recovery, 'run', {'goal': 'g1'})
            self.assertEqual(recovery.progress('engineering:run'), original)
            recovery.progress('engineering:empty', {})
            with self.assertRaisesRegex(ValueError, 'unsupported_checkpoint_version'):
                EngineeringCheckpoint(recovery, 'empty', {'goal': 'g1'})
            self.assertEqual(recovery.progress('engineering:empty'), {})

    def test_missing_human_decision_waits_and_saved_answer_is_reused(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'state.sqlite'
            binding = dict(goal='g1', profile='p1', bundle='b1')
            first = EngineeringCheckpoint(Recovery(path), 'run', binding)
            with self.assertRaisesRegex(ValueError, 'human_required'):
                first.require_decision('seam', 'Approve the fixture seam')
            fresh = EngineeringCheckpoint(Recovery(path), 'run', binding)
            self.assertEqual(fresh.state['next_action'], 'wait_human')
            self.assertEqual(fresh.state['questions']['seam']['question'], 'Approve the fixture seam')
            with self.assertRaisesRegex(ValueError, 'human_required'):
                fresh.perform('dependent:0', {}, lambda: self.fail('dependent work ran'))
            fresh.record_decision('seam', 'approved', scope=fresh.state['questions']['seam']['scope'])
            resumed = EngineeringCheckpoint(Recovery(path), 'run', binding)
            self.assertEqual(resumed.require_decision('seam', 'Approve the fixture seam'), 'approved')
            self.assertEqual(resumed.perform('dependent:0', {}, lambda: {'ok': True}), {'ok': True})

    def test_confirmed_receipt_cannot_be_reinterpreted_with_changed_parameters(self):
        with tempfile.TemporaryDirectory() as tmp:
            recovery = Recovery(Path(tmp) / 'state.sqlite')
            checkpoint = EngineeringCheckpoint(recovery, 'run', {'goal': 'fixture'})
            checkpoint.perform('plan:0', {'skill': 'tdd'}, lambda: {'receipt': 'kept'})
            with self.assertRaisesRegex(ValueError, 'phase_binding_changed'):
                checkpoint.perform('plan:0', {'skill': 'different'}, lambda: self.fail('ran changed phase'))
            self.assertEqual(checkpoint.state['records']['plan:0']['result'], {'receipt': 'kept'})


class PlanningRecoveryTests(unittest.TestCase):
    def test_scoped_answer_is_not_overwritten_by_same_name_different_question(self):
        from tools.engineering_resume import prepare_planning
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'manifest.json').write_text('{}')
            checkpoint = EngineeringCheckpoint(Recovery(root / 'state.sqlite'), 'run', {'goal': 'fixture'})
            for question, value in [('Current?', 'current answer'), ('Different?', 'other answer')]:
                with self.assertRaisesRegex(ValueError, 'human_required'):
                    checkpoint.require_decision('policy', question)
                checkpoint.record_decision('policy', value, scope=checkpoint.state['questions']['policy']['scope'])
            received = []

            class Role:
                bundle = root
                profile_digest = 'fixture'

                def validate_phase(self, *args):
                    pass

                def execute(self, phase, skill, context, tools):
                    received.append(context)
                    return {'result': '{"body":"fixture","questions":[]}'}

            prepare_planning(checkpoint, Role(), 'spec', {}, [], {'policy': 'Current?'})
            self.assertIn('current answer', str(received))
            self.assertNotIn('other answer', str(received))

    def test_every_question_blocks_until_answered(self):
        from tools.engineering_resume import prepare_planning
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'manifest.json').write_text('{}')
            checkpoint = EngineeringCheckpoint(Recovery(root / 'state.sqlite'), 'run', {'goal': 'fixture'})

            class Role:
                bundle = root
                profile_digest = 'fixture'

                def validate_phase(self, *args):
                    pass

                def execute(self, *args):
                    return {'result': '{"body":"fixture","questions":[{"name":"A","question":"A?"},{"name":"B","question":"B?"}]}'}

            with self.assertRaisesRegex(ValueError, 'human_required'):
                prepare_planning(checkpoint, Role(), 'spec', {}, [], {})
            checkpoint.record_decision('A', 'approved', scope=checkpoint.state['questions']['A']['scope'])
            fresh = EngineeringCheckpoint(Recovery(root / 'state.sqlite'), 'run', {'goal': 'fixture'})
            self.assertEqual(fresh.state['questions']['B']['question'], 'B?')
            with self.assertRaisesRegex(ValueError, 'human_required'):
                fresh.perform('dependent', {}, lambda: self.fail('ran without B'))

    def test_invalid_planning_json_persists_diagnostic_on_restart(self):
        from tools.engineering_resume import prepare_planning
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'manifest.json').write_text('{}')
            checkpoint = EngineeringCheckpoint(Recovery(root / 'state.sqlite'), 'run', {'goal': 'fixture'})

            class Role:
                bundle = root
                profile_digest = 'fixture'

                def validate_phase(self, *args):
                    pass

                def execute(self, *args):
                    return {'result': 'not JSON'}

            with self.assertRaisesRegex(ValueError, 'planning_result_invalid'):
                prepare_planning(checkpoint, Role(), 'spec', {}, [], {})
            fresh = EngineeringCheckpoint(Recovery(root / 'state.sqlite'), 'run', {'goal': 'fixture'})
            self.assertEqual(fresh.state['stop_reason'], 'planning_result_invalid')


if __name__ == '__main__':
    unittest.main()
