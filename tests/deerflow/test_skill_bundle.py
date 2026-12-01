"""Public profile-to-native-activation boundary; no model or credentials."""
from pathlib import Path
import os
import shutil
import json
from hashlib import sha256

import pytest

from tools.deerflow_skills import SkillSession, SkillAdmissionError


ROOT = Path(os.environ.get('SKILL_BUNDLE_ROOT', '/bundle'))


def test_pinned_profile_activates_native_skill_and_resources():
    session = SkillSession.open(ROOT, ROOT / 'profiles/activation.json', {'read_file'})
    activated = session.activate('tdd', 'test the fixture', actor='controller')
    assert activated['name'] == 'tdd'
    assert activated['path'] == '/bundle/skills/custom/tdd/SKILL.md'
    assert 'Red before green' in activated['content']
    assert 'tests.md' in activated['resources']
    assert session.tools == frozenset({'read_file'})


def test_role_profile_is_preserved_at_activation(tmp_path):
    profile = tmp_path / 'review.json'
    shutil.copyfile(ROOT / 'profiles/activation.json', profile)
    session = SkillSession.open(ROOT, profile, {'read_file'})
    profile.write_text('{}')
    with pytest.raises(ValueError):
        session.activate('tdd', 'resume', actor='controller')


def test_profile_cannot_project_skills_outside_container_namespace(tmp_path):
    profile = json.loads((ROOT / 'profiles/activation.json').read_text())
    profile['container_root'] = '/bundle/../credentials'
    path = tmp_path / 'profile.json'
    path.write_text(json.dumps(profile))
    with pytest.raises(SkillAdmissionError, match='invalid_container_root'):
        SkillSession.open(ROOT, path, {'read_file'})


def test_model_cannot_activate_operator_only_skill_or_gain_tools():
    session = SkillSession.open(ROOT, ROOT / 'profiles/activation.json', {'read_file'})
    assert 'implement' not in {s.name for s in session.catalog(actor='model')}
    with pytest.raises(SkillAdmissionError, match='activation_denied'):
        session.activate('implement', 'bypass approval', actor='model')
    assert session.activate('implement', 'approved ticket', actor='controller')['name'] == 'implement'
    assert session.tools == frozenset({'read_file'})


@pytest.mark.parametrize('damage', ['changed', 'missing_resource', 'shadow'])
def test_changed_bundle_is_rejected_before_activation(tmp_path, damage):
    root = tmp_path / 'bundle'
    shutil.copytree(ROOT, root)
    session = SkillSession.open(root, root / 'profiles/activation.json', {'read_file'})
    if damage == 'changed':
        (root / 'skills/custom/tdd/SKILL.md').write_text('changed')
    elif damage == 'missing_resource':
        (root / 'skills/custom/tdd/tests.md').unlink()
    else:
        shutil.copytree(root / 'skills/custom/tdd', root / 'skills/public/tdd')
    with pytest.raises(SkillAdmissionError):
        SkillSession.open(root, root / 'profiles/activation.json', {'read_file'})
    with pytest.raises(SkillAdmissionError):
        session.activate('tdd', 'resume', actor='controller')


@pytest.mark.parametrize('damage', ['tool', 'dependency', 'skill'])
def test_incomplete_profile_is_rejected(tmp_path, damage):
    profile = json.loads((ROOT / 'profiles/activation.json').read_text())
    if damage == 'tool':
        profile['required_tools'].append('run_unrestricted_shell')
    elif damage == 'dependency':
        profile['skills'].remove('codebase-design')
    else:
        profile['skills'].append('absent-skill')
    path = tmp_path / 'profile.json'
    path.write_text(json.dumps(profile))
    with pytest.raises(SkillAdmissionError, match='missing_'):
        SkillSession.open(ROOT, path, {'read_file'})


def repin(root):
    manifest = json.loads((root / 'manifest.json').read_text())
    manifest['files'] = {p.relative_to(root).as_posix(): sha256(p.read_bytes()).hexdigest()
                         for p in [root / 'LICENSE', *(root / 'skills').rglob('*.md')]}
    (root / 'manifest.json').write_text(json.dumps(manifest))
    profile_path = root / 'profiles/activation.json'
    profile = json.loads(profile_path.read_text())
    profile['bundle_sha256'] = sha256((root / 'manifest.json').read_bytes()).hexdigest()
    profile_path.write_text(json.dumps(profile))


def test_reviewed_but_incompatible_frontmatter_is_rejected(tmp_path):
    root = tmp_path / 'bundle'
    shutil.copytree(ROOT, root)
    skill = root / 'skills/custom/tdd/SKILL.md'
    skill.write_text(skill.read_text().replace('name: tdd', 'name: tdd\nunsupported-key: true'))
    repin(root)
    with pytest.raises(SkillAdmissionError, match='incompatible_skill'):
        SkillSession.open(root, root / 'profiles/activation.json', {'read_file'})


def test_even_pinned_shadow_is_rejected(tmp_path):
    root = tmp_path / 'bundle'
    shutil.copytree(ROOT, root)
    shutil.copytree(root / 'skills/custom/tdd', root / 'skills/public/tdd')
    repin(root)
    with pytest.raises(SkillAdmissionError, match='unexpected_skill_file'):
        SkillSession.open(root, root / 'profiles/activation.json', {'read_file'})
