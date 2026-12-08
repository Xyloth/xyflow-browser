"""Nonsecret source identity for diagnosing installed versus running builds."""
import ast
import hashlib
import json
from pathlib import Path
import re


_VERSION = re.compile(r"[0-9]{1,6}\.[0-9]{1,6}\.[0-9]{1,6}")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_RELEASE_FIELDS = frozenset({"version", "production_source_sha256", "release_evidence"})
_TOOL_NAMES = tuple(sorted("browser_" + name for name in (
    "status", "list_pages", "observe", "open_page", "navigate", "click", "fill",
    "upload", "screenshot", "acquire", "renew", "release", "receipt", "reconcile",
    "reconcile_closed", "pause", "resume", "reconnect", "press_key", "drag",
    "recovery_status", "recovery_plan", "feedback_report", "feedback_list", "feedback_update",
    "repair_connection", "pool_status", "workspace", "cancel_connection")))
# Public MCP spelling reads naturally; the wire method remains feedback_report.
_TOOL_NAMES = tuple(sorted(name.replace("browser_feedback_report", "browser_report_feedback") for name in _TOOL_NAMES))
_CAPABILITY_IDS = (
    "shared_broker", "leased_fenced_mutations", "durable_at_most_once_receipts",
    "keyboard_reorder", "accessible_element_drag", "lease_renewal",
    "expected_tab_close", "closed_target_reconciliation", "bounded_observations",
    "observed_uid_targets", "state_snapshot_v2", "selected_option_values",
    "document_write_editor_identity", "read_and_dispatch_provenance",
    "verified_release_status",
    "typed_bounded_recovery", "late_read_transport_preservation",
    "durable_failure_and_idea_log", "supported_native_recovery_skill",
    "observation_first_connection_repair", "independent_worker_pool", "managed_workspace_affinity",
    "connection_aware_recovery_plans", "opaque_owner_liveness",
    "approved_connection_preference", "attempt_bound_connection_cancellation", "bounded_denial_provenance",
    "operation_scoped_access_results",
    "owner_selected_file_uploads", "upload_owner_settings",
)


def _bounded_json(path, limit):
    """Read a local record without ever returning its arbitrary contents."""
    with path.open('rb') as stream:
        raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise ValueError('Record too large')
    def unique_object(pairs):
        value = {}
        for key, item in pairs:
            if key in value:
                raise ValueError('Duplicate object key')
            value[key] = item
        return value
    value = json.loads(raw.decode('utf-8-sig'), object_pairs_hook=unique_object)
    if not isinstance(value, dict):
        raise ValueError('Record is not an object')
    return value


def _on_disk_version(root):
    """Parse the version declaration; do not import or execute edited source."""
    try:
        with (root/'browser_workstation'/'__init__.py').open('rb') as stream:
            source = stream.read(4097)
        if len(source) > 4096:
            return None
        values = []
        for statement in ast.parse(source.decode('utf-8-sig')).body:
            if isinstance(statement, ast.Assign) and any(isinstance(target, ast.Name) and target.id == '__version__' for target in statement.targets):
                value = statement.value
                values.append(value.value if isinstance(value, ast.Constant) else None)
        if len(values) == 1 and isinstance(values[0], str) and _VERSION.fullmatch(values[0]):
            return values[0]
    except (OSError, ValueError, SyntaxError, UnicodeError):
        pass
    return None


def release_status(root, startup_identity, running_version, build=None):
    """Self-description reaches old adapters through their unchanged status call.

    The pointer describes a local release record, not a remote update service
    or a signature. A source release proves matching recorded source identity;
    it does not establish installation, Chrome consent or current connectivity.
    Historical installed receipts remain readable with their scope explicit.
    Missing/malformed records never establish currency. This performs bounded
    local reads only; it cannot reconnect or restart anything.
    """
    root = Path(root).resolve()
    build = build if build is not None else build_status(root, startup_identity)
    disk_version = _on_disk_version(root)
    result = {
        'name': 'XyFlow Browser', 'server_id': 'xyflow-browser',
        'running_version': running_version,
        'on_disk_version': disk_version,
        'tool_count': len(_TOOL_NAMES), 'tool_names': list(_TOOL_NAMES),
        'capability_ids': list(_CAPABILITY_IDS),
        'notes_path': str(root/'UPDATES.md'),
        'catalog_path': str(root/'TOOL-CATALOG.md'),
        'validation_path': str(root/'VALIDATION.md'),
        'improvements_path': str(root/'IMPROVEMENTS.md'),
        'upload_settings_path': str(root/'docs'/'UPLOAD-SETTINGS.md'),
        'recovery_design_path': str(root/'RECOVERY-DESIGN.md'),
        'release_pointer_path': str(root/'CURRENT-RELEASE.json'),
        'catalog_refresh': {
            'shared_broker_applies_to_existing_adapters': True,
            'cached_tool_schemas_may_be_older': True,
            'automatic_refresh_or_restart_performed': False,
            'next_action': 'read_notes_and_refresh_tool_catalog_if_needed',
        },
        'release': {
            'pointer_state': 'missing', 'record_state': 'not_checked',
            'latest_verified': False,
            'validation_scope': 'unverified',
            'integrity_basis': 'local_sha256_consistency',
            'connection_verified': False,
            'recorded_connection_verified': False,
            'running_source_matches_release': False,
            'on_disk_source_matches_release': False,
            'running_version_matches_release': False,
            'on_disk_version_matches_release': False,
        },
    }
    release = result['release']
    try:
        pointer = _bounded_json(root/'CURRENT-RELEASE.json', 32768)
    except FileNotFoundError:
        return result
    except (OSError, ValueError, UnicodeError, RecursionError):
        release['pointer_state'] = 'invalid_or_unreadable'
        return result
    version = pointer.get('version')
    digest = pointer.get('production_source_sha256')
    evidence = pointer.get('release_evidence')
    if (set(pointer) != _RELEASE_FIELDS or not isinstance(version, str)
            or not _VERSION.fullmatch(version) or not isinstance(digest, str)
            or not _SHA256.fullmatch(digest) or not isinstance(evidence, str)
            or not re.fullmatch(r'evidence/RELEASE-' + re.escape(version) + r'-[0-9]{8}\.json', evidence)):
        release['pointer_state'] = 'invalid'
        return result
    release.update(pointer_state='valid', version=version,
                   production_source_sha256=digest,
                   release_evidence_path=str(root/evidence))
    try:
        record = _bounded_json(root/evidence, 262144)
    except FileNotFoundError:
        release['record_state'] = 'missing'
        return result
    except (OSError, ValueError, UnicodeError, RecursionError):
        release['record_state'] = 'invalid_or_unreadable'
        return result
    record_status = record.get('status')
    if (record.get('product') != 'XyFlow Browser' or record.get('version') != version
            or record.get('production_source_sha256') != digest
            or record_status not in ('installed_connected_verified', 'source_release_verified')):
        release['record_state'] = 'mismatch_or_unverified'
        return result
    source_only = record_status == 'source_release_verified'
    release.update(record_state='matching_verified_record',
                   validation_scope='source_release' if source_only else 'historical_installed_connection',
                   recorded_connection_verified=not source_only,
                   running_source_matches_release=startup_identity == digest,
                   on_disk_source_matches_release=build.get('current_source_sha256') == digest,
                   running_version_matches_release=running_version == version,
                   on_disk_version_matches_release=disk_version == version)
    release['latest_verified'] = (build.get('source_matches_startup') is True
        and all(release[key] for key in ('running_source_matches_release',
            'on_disk_source_matches_release', 'running_version_matches_release',
            'on_disk_version_matches_release')))
    return result


def source_identity(root):
    root=Path(root)
    paths=sorted((root/'browser_workstation').glob('*.py'))
    paths += [root/'browser_workstation'/'backend-entry.mjs',root/'run_broker.py',root/'run_mcp.py']
    paths += sorted((root/'desktop').glob('*.mjs'))
    digest=hashlib.sha256()
    for path in sorted(paths):
        digest.update(path.relative_to(root).as_posix().encode('utf-8')+b'\0')
        digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def build_status(root, startup_identity):
    try:
        current=source_identity(root)
    except OSError:
        current=None
    return {'startup_source_sha256':startup_identity,'current_source_sha256':current,
            'source_matches_startup':current is not None and current==startup_identity,
            'restart_required':current is None or current!=startup_identity}
