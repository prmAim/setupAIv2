"""Pinned, operator-owned skill profile admission and native slash activation.

Call before claim/model construction. Mount the bundle read-only; do not expose
its mutable source or the full host skill directory to a candidate. Tool names
are supplied by the trusted role assembler, never by a model or skill body.
"""
from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path, PurePosixPath
import re


class SkillAdmissionError(ValueError):
    """Safe machine-readable reason, without file contents or credentials."""


def _read(path):
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 1024 * 1024:
        raise SkillAdmissionError('invalid_bundle_file')
    return path.read_bytes()


def bundle_digest(root):
    return sha256(_read(Path(root) / "manifest.json")).hexdigest()


@dataclass(frozen=True)
class SkillSession:
    root: Path
    profile_path: Path
    profile: dict
    manifest: dict
    tools: frozenset

    @classmethod
    def open(cls, root, profile_path, tools):
        from deerflow.skills.frontmatter import split_skill_markdown
        from deerflow.skills.validation import validate_skill_frontmatter_text

        try:
            root = Path(root)
            if root.is_symlink() or any(p.is_symlink() for p in root.parents):
                raise SkillAdmissionError('unsafe_bundle_root')
            profile = json.loads(_read(Path(profile_path)))
            container_root = PurePosixPath(profile['container_root'])
            if (not container_root.is_absolute() or str(container_root) != profile['container_root']
                    or len(container_root.parts) < 2 or any(
                        not re.fullmatch(r'[A-Za-z0-9_-]+', part) for part in container_root.parts[1:])):
                raise SkillAdmissionError('invalid_container_root')
            raw = _read(root / 'manifest.json')
            if profile['schema'] != 1 or sha256(raw).hexdigest() != profile['bundle_sha256']:
                raise SkillAdmissionError('bundle_changed')
            manifest = json.loads(raw)
            if manifest['schema'] != 1 or not manifest['skills']:
                raise SkillAdmissionError('invalid_manifest')
            if any(not re.fullmatch(r'[a-z0-9]+(?:-[a-z0-9]+)*', name) for name in manifest['skills']):
                raise SkillAdmissionError('invalid_skill_name')
            requested = profile['skills']
            if not requested or len(set(requested)) != len(requested):
                raise SkillAdmissionError('invalid_skill_selection')
            if not set(profile['required_tools']) <= set(tools):
                raise SkillAdmissionError('missing_tool')
            for name in requested:
                if name not in manifest['skills']:
                    raise SkillAdmissionError('missing_skill')
                if not set(manifest['skills'][name]['dependencies']) <= set(requested):
                    raise SkillAdmissionError('missing_skill_dependency')
            for item, digest in manifest['files'].items():
                relative = PurePosixPath(item)
                if relative.is_absolute() or str(relative) != item or any(
                        not re.fullmatch(r'[A-Za-z0-9_.-]+', p) or p in ('.', '..') for p in relative.parts):
                    raise SkillAdmissionError('unsafe_bundle_path')
                if item != 'LICENSE' and (len(relative.parts) < 4
                        or relative.parts[:2] != ('skills', 'custom')
                        or relative.parts[2] not in manifest['skills']
                        or ('SKILL.md' in relative.parts[3:] and len(relative.parts) != 4)):
                    raise SkillAdmissionError('unexpected_skill_file')
                target = root / item
                if any(p.is_symlink() for p in target.parents) or sha256(_read(target)).hexdigest() != digest:
                    raise SkillAdmissionError('bundle_changed')
            actual = set()
            for path in (root / 'skills').rglob('*'):
                if path.is_symlink():
                    raise SkillAdmissionError('unsafe_bundle_path')
                if path.is_file():
                    actual.add(path.relative_to(root).as_posix())
            if actual != {p for p in manifest['files'] if p.startswith('skills/')}:
                raise SkillAdmissionError('unexpected_skill_file')
            for name, info in manifest['skills'].items():
                path = root / 'skills/custom' / name / 'SKILL.md'
                text = _read(path).decode('utf-8')
                valid, _, _ = validate_skill_frontmatter_text(text)
                parts, _ = split_skill_markdown(text)
                if (not valid or parts is None or parts.metadata['name'] != name
                        or parts.metadata.get('required-secrets') or not parts.body.strip()
                        or type(info['manual_only']) is not bool or info['license'] != 'MIT'):
                    raise SkillAdmissionError('incompatible_skill')
            session = cls(root, Path(profile_path), profile, manifest, frozenset(tools))
            session.catalog()  # Resolve native parser/enabled state before any side effect.
            return session
        except SkillAdmissionError:
            raise
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            raise SkillAdmissionError('invalid_skill_bundle') from None

    def catalog(self, *, actor='controller'):
        from deerflow.skills.storage import LocalSkillStorage

        storage = LocalSkillStorage(host_path=str(self.root / 'skills'),
                                    container_path=self.profile['container_root'])
        skills = storage.load_skills(enabled_only=False)
        if {s.name for s in skills} != set(self.manifest['skills']):
            raise SkillAdmissionError('native_catalog_mismatch')
        selected = [s for s in skills if s.name in self.profile['skills']]
        if any(not s.enabled for s in selected):
            raise SkillAdmissionError('skill_disabled')
        if actor not in ('controller', 'model'):
            raise SkillAdmissionError('invalid_actor')
        return [s for s in selected if actor == 'controller' or not self.manifest['skills'][s.name]['manual_only']]

    def activate(self, name, task, *, actor):
        from deerflow.skills.slash import resolve_slash_skill

        # Revalidate pinned bytes at the activation boundary; permission is not
        # inherited from a previously successful admission.
        current = type(self).open(self.root, self.profile_path, self.tools)
        if current.profile != self.profile:
            raise SkillAdmissionError('profile_changed')
        if name not in {s.name for s in current.catalog(actor=actor)}:
            raise SkillAdmissionError('activation_denied')
        resolved = resolve_slash_skill('/' + name + ' ' + task, current.catalog(actor=actor),
                                       available_skills=set(self.profile['skills']),
                                       container_base_path=self.profile['container_root'])
        if resolved is None:
            raise SkillAdmissionError('activation_denied')
        skill = resolved.skill
        prefix = 'skills/custom/' + name + '/'
        resources = {p[len(prefix):]: _read(self.root / p).decode('utf-8')
                     for p in self.manifest['files'] if p.startswith(prefix) and p != prefix + 'SKILL.md'}
        return dict(name=skill.name, path=resolved.container_file_path, task=resolved.remaining_text,
                    content=_read(skill.skill_file).decode('utf-8'), resources=resources,
                    bundle_digest=self.profile['bundle_sha256'])
