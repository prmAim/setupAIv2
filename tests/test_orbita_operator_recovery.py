import unittest
from tools.orbita_operator_recovery import recovery_packet, RUN, PACKET_DIGEST
from tools.orbita_pilot_worker import PilotStop
from tools.cycle_recovery import fingerprint
from unittest.mock import patch


class PacketRecoveryTests(unittest.TestCase):
    def test_only_revision_and_grant_can_change_from_recovery_receipt(self):
        sample = dict(issue_claimed=True, setupai_commit='1d63759eb26500f3795ba6bd8f802b080adab5e9',
                      live_authorized=False, max_repairs=2)
        with patch('tools.orbita_operator_recovery.PACKET_DIGEST', fingerprint(sample)):
            self.assertTrue(recovery_packet(sample | dict(setupai_commit='f'*40,live_authorized=True), RUN))
            for changed, run in [(dict(max_repairs=3), RUN), ({}, 'f'*32)]:
                with self.assertRaises(PilotStop):
                    recovery_packet(sample | changed, run)
