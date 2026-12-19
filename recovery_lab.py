"""Exercise the pinned TransferLab recovery code in a synthetic Pages repository."""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
from hashlib import file_digest, sha256
from io import BytesIO
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import subprocess
import sys
import tarfile
from tempfile import TemporaryDirectory
from time import sleep
from urllib.parse import quote
from urllib.request import Request, build_opener


PR_SHA = 'b51706afec2d455c1ee1aa95f4cf79872428f7b1'
ORIGINAL_PR_SHA = 'b3f0d97e2815ec28a73b680017a890698f7727de'
ORIGINAL_RUN = (50508352544, 1)
LAB = 'gosha-tech/transferlab-pages-recovery-test'
SITE_URL = 'https://gosha-tech.github.io/transferlab-pages-recovery-test/'
SOURCE = 'https://github.com/gosha-tech/transferlab.git'
ROOT = Path(__file__).resolve().parent
RECEIPT = 'data/refresh_status.json'
MANIFEST = 'data/refresh_manifest.json'


def write_json(path, payload):
    path.parent.mkdir(exist_ok=True, parents=True)
    path.write_text(json.dumps(payload, indent=2, sort_keys=True) + '\n', encoding='utf-8')


def read_json(path):
    return json.loads(path.read_bytes())


def file_sha(path):
    with path.open('rb') as stream:
        return file_digest(stream, 'sha256').hexdigest()


def subject_directory():
    runner = Path(os.environ['RUNNER_TEMP'])
    destination = runner / 'transferlab-pr15-code'
    if (destination / 'scripts/refresh_release.py').is_file():
        return destination
    destination.mkdir()
    with TemporaryDirectory(dir=runner) as directory:
        git = ['git', '--git-dir', f'{directory}/source.git']
        subprocess.run([*git, 'init', '--quiet', '--bare'], check=True)
        subprocess.run([*git, 'fetch', '--quiet', '--no-tags', '--depth=1', SOURCE, PR_SHA], check=True)
        assert subprocess.check_output([*git, 'rev-parse', 'FETCH_HEAD'], text=True).strip() == PR_SHA
        archive = Path(directory) / 'scripts.tar'
        subprocess.run([*git, 'archive', '--format=tar', '-o', str(archive), PR_SHA, 'scripts'], check=True)
        with tarfile.open(archive, 'r:') as stream:
            stream.extractall(destination, filter='data')
    return destination


def release_command(subject, script, *args, env=None):
    command = [sys.executable, '-B', str(subject / 'scripts' / script), *map(str, args)]
    subprocess.run(command, check=True, env=env)


def package_hashes(archive):
    files = {}
    with tarfile.open(archive, 'r:') as bundle:
        for member in bundle.getmembers():
            path = PurePosixPath(member.name)
            if not member.isfile():
                assert member.isdir(), member.name
                continue
            assert not path.is_absolute() and '..' not in path.parts and path.as_posix() not in files
            with bundle.extractfile(member) as stream:
                files[path.as_posix()] = file_digest(stream, 'sha256').hexdigest()
    return files


def prepare(subject, release):
    from refresh_observations import compare_provider, fixture_signature

    started = datetime.now(timezone.utc)
    env = {**os.environ, 'REFRESH_STARTED_AT': started.isoformat()}
    run_id = int(env['GITHUB_RUN_ID'])
    proof = ROOT / 'proof'
    proof.mkdir()
    source = subject / 'data/asa_mls.json'
    release_command(subject, 'verify_current_sync.py', '--capture-baseline', proof / 'baseline.json')
    day = started.date().isoformat()
    year = str(started.year)
    player = {'id': 'synthetic-player', 'name': 'Synthetic Player', 'team': 'Example Test FC'}
    stats = {'matches': 1, 'minutes': 90, 'goals': 1, 'assists': 0}
    fixtures = {'synthetic-fixture': [started.isoformat(), started.isoformat()]}
    snapshot = {'schema_version': 1, 'current_year': year, 'updated_at': started.isoformat(),
                'seasons': {year: {'fixtures': 1, 'fixtures_with_player_rows': 1,
                                   'fixture_catalog': fixtures, 'fixture_revision': fixture_signature(fixtures),
                                   'observed_fixture_ids': ['synthetic-fixture'],
                                   'players': {player['id']: {'last_match_date': day, 'stats': stats}}}}}
    write_json(source, snapshot)
    changes = compare_provider('asa', {}, snapshot, started.date())
    write_json(proof / 'provider-reports/asa.json', {
        'provider': 'asa', 'attempted_at': started.isoformat(), 'result': 'updated',
        'snapshot': {'file': source.name, 'sha256': file_sha(source)}, 'validated_changes': changes,
    })
    draft = proof / 'draft.json'
    release_command(subject, 'verify_current_sync.py', '--provider-reports', proof / 'provider-reports',
                    '--baseline-snapshot', proof / 'baseline.json', '--output', draft, env=env)
    evidence = read_json(draft)
    assert evidence['status'] == 'partial' and evidence['updated_current_sources'] == ['asa_mls'], evidence

    site = ROOT / '_site'
    (site / 'assets').mkdir(parents=True)
    (site / 'index.html').write_text(
        '<!doctype html><html lang="en"><meta charset="utf-8"><meta name="robots" content="noindex">'
        '<title>Pages recovery test</title><link rel="stylesheet" href="assets/site.css">'
        '<main><h1>Pages recovery test</h1><p>Synthetic football data for the recovery test.</p></main>'
        '<script id="embeddedData" type="application/json">'
        + json.dumps({'players': [player], 'fixture': stats, 'origin': run_id}) + '</script></html>\n',
        encoding='utf-8')
    (site / 'assets/site.css').write_text('body { font: 18px system-ui; margin: 3rem; }\n', encoding='utf-8')
    write_json(site / 'data/fixture.json', {'player_id': player['id'], 'stats': stats, 'origin': run_id})
    checked = proof / 'checked.json'
    release_command(subject, 'refresh_release.py', 'capture', '--site', site, '--checked', checked)
    assert release.load_site(site / 'index.html')['fixture'] == stats
    assert read_json(site / 'data/fixture.json')['stats'] == stats
    print(f'Prepared and validated synthetic build from {PR_SHA}')


def seal(subject, release):
    site, proof = ROOT / '_site', ROOT / 'proof'
    receipt = proof / 'receipt.json'
    release_command(subject, 'refresh_release.py', 'seal', '--site', site, '--require-draft',
                    '--draft', proof / 'draft.json', '--checked', proof / 'checked.json', '--receipt', receipt)
    release.verify_seal(site, receipt, subject / 'data')
    # Seal a second, independently valid fixture package for the negative control.
    foreign = ROOT / '_foreign'
    shutil.copytree(site, foreign)
    with (foreign / 'index.html').open('a', encoding='utf-8') as page:
        page.write('<!-- Different, independently sealed fixture build -->\n')
    foreign_checked = release.candidate_fingerprint(foreign, subject / 'data')
    foreign_receipt = release.seal(foreign, foreign_checked, read_json(proof / 'draft.json'), data=subject / 'data')
    release.verify_payload(foreign, foreign_receipt)
    assert foreign_receipt['publication'] != read_json(receipt)['publication']


def record(subject, release):
    tar = Path(os.environ['RUNNER_TEMP']) / 'artifact.tar'
    expected = read_json(ROOT / 'proof/receipt.json')
    release.verify_seal(ROOT / '_site', ROOT / 'proof/receipt.json', subject / 'data')
    hashes = package_hashes(tar)
    manifest = read_json(ROOT / '_site' / MANIFEST)
    assert set(hashes) == set(manifest) | {MANIFEST, RECEIPT}
    assert all(hashes[name] == digest for name, digest in manifest.items())
    assert hashes[MANIFEST] == expected['publication']['payload_sha256']
    assert hashes[RECEIPT] == file_sha(ROOT / 'proof/receipt.json')
    output = {'subject_commit': PR_SHA, 'origin_run': expected['run_id'], 'origin_attempt': expected['run_attempt'],
              'archive_sha256': file_sha(tar), 'original_file_sha256': hashes,
              'publication': expected['publication']}
    write_json(ROOT / 'proof/origin.json', output)
    print(json.dumps(output, sort_keys=True))


def persist(subject, release):
    receipt = ROOT / 'proof/receipt.json'
    release.verify_seal(ROOT / '_site', receipt, subject / 'data')
    (ROOT / 'data').mkdir(exist_ok=True)
    shutil.copyfile(receipt, ROOT / RECEIPT)
    shutil.copyfile(subject / 'data/asa_mls.json', ROOT / 'data/asa_mls.json')


def select_recovery():
    import verify_current_sync as planner

    # Keep the production decision and run/job checks. Route their reads to the lab.
    planner.ROOT = ROOT
    planner.PUBLIC_RECEIPT = SITE_URL + RECEIPT
    planner.ACTIONS_API = f'https://api.github.com/repos/{LAB}/actions'
    planner.check_scheduled_run()
    receipt = read_json(ROOT / RECEIPT)
    expected = {'mode=restore', f"origin_run={receipt['run_id']}", f"origin_attempt={receipt['run_attempt']}"}
    outputs = set(Path(os.environ['GITHUB_OUTPUT']).read_text(encoding='utf-8').splitlines())
    assert expected <= outputs, f'Expected recovery of the origin run, got {outputs}'


def corrupt_copy(archive, destination):
    changed = False
    with tarfile.open(archive, 'r:') as original, tarfile.open(destination, 'w:') as altered:
        for member in original.getmembers():
            if not member.isfile():
                altered.addfile(member)
                continue
            with original.extractfile(member) as stream:
                content = stream.read()
            if PurePosixPath(member.name).as_posix() == 'index.html':
                content += b'<!-- fixture damage for negative control -->\n'
                member.size = len(content)
                changed = True
            altered.addfile(member, BytesIO(content))
    assert changed


def reject_package(release, archive, site, expected, origin, destination, reason):
    try:
        release.restore_artifact(archive, site, expected, origin, destination)
    except ValueError as error:
        assert reason in str(error), (reason, str(error))
        assert not site.exists(), 'A rejected artifact left a deployable destination'
        return str(error)
    raise AssertionError('Untrusted fixture artifact was accepted')


def recover(subject, release):
    runner = Path(os.environ['RUNNER_TEMP'])
    archive = runner / 'previous-pages/artifact.tar'
    foreign = runner / 'foreign-pages/artifact.tar'
    proof = read_json(runner / 'origin-proof/origin.json')
    receipt = read_json(ROOT / RECEIPT)
    origin = (int(os.environ['ORIGIN_RUN']), int(os.environ['ORIGIN_ATTEMPT']))
    destination = (int(os.environ['GITHUB_RUN_ID']), int(os.environ['GITHUB_RUN_ATTEMPT']))
    assert destination[0] != origin[0]
    assert (proof['origin_run'], proof['origin_attempt']) == origin
    expected_build_commit = ORIGINAL_PR_SHA if origin == ORIGINAL_RUN else PR_SHA
    assert proof['subject_commit'] == expected_build_commit and proof['publication'] == receipt['publication']
    assert proof['archive_sha256'] == file_sha(archive)
    assert proof['original_file_sha256'] == package_hashes(archive)

    with TemporaryDirectory(dir=runner) as parent:
        scratch = Path(parent)
        damaged = scratch / 'damaged.tar'
        corrupt_copy(archive, damaged)
        with tarfile.open(foreign, 'r:') as bundle:
            bundle.extractall(scratch / 'foreign', filter='data')
        foreign_receipt = read_json(scratch / 'foreign' / RECEIPT)
        release.verify_payload(scratch / 'foreign', foreign_receipt)
        assert foreign_receipt['publication'] != receipt['publication']
        rejected = {
            'corrupted_payload': reject_package(release, damaged, scratch / 'reject-damaged', receipt,
                origin, destination, 'Validated Pages payload changed'),
            'foreign_valid_build': reject_package(release, foreign, scratch / 'reject-foreign', receipt,
                origin, destination, 'saved release receipt differs'),
            'wrong_workflow_attempt': reject_package(release, archive, scratch / 'reject-attempt', receipt,
                (origin[0], origin[1] + 1), destination, 'does not authorize this artifact'),
        }

    inputs_before = release.snapshot_digests(ROOT / 'data')
    assert inputs_before == receipt['snapshot_sha256']
    site = ROOT / '_site'
    release_command(subject, 'refresh_release.py', 'restore', '--site', site, '--archive', archive,
                    '--receipt', ROOT / RECEIPT, '--origin-run', origin[0], '--origin-attempt', origin[1])
    assert release.snapshot_digests(ROOT / 'data') == inputs_before
    recovered = release.recovery_receipt(receipt, *destination)
    release.verify_payload(site, recovered)
    checks = {path.relative_to(site).as_posix(): file_sha(path) for path in site.rglob('*') if path.is_file()}
    before = proof['original_file_sha256']
    assert checks.keys() == before.keys()
    assert {name for name in checks if checks[name] != before[name]} == {RECEIPT}
    output = {**proof, 'recovery_code_commit': PR_SHA, 'restored_file_sha256': checks,
              'recovery_run': destination[0],
              'recovery_attempt': destination[1], 'expected_recovery_receipt': recovered,
              'rejected_artifacts': rejected, 'synthetic_snapshot_sha256': inputs_before}
    write_json(ROOT / 'restored-proof/recovery.json', output)
    print(json.dumps(output, sort_keys=True))


def verify_live(release):
    from api_football import NoRedirect
    import verify_current_sync as planner

    assert os.environ['LAB_DEPLOYED_URL'].rstrip('/') + '/' == SITE_URL
    proof = read_json(ROOT / 'restored-proof/recovery.json')
    old = read_json(ROOT / RECEIPT)
    planner.ACTIONS_API = f'https://api.github.com/repos/{LAB}/actions'
    opener = build_opener(NoRedirect())
    expected = proof['restored_file_sha256']

    for attempt in range(12):
        try:
            payload = {}
            checks = {}
            for name, digest in expected.items():
                assert not PurePosixPath(name).is_absolute() and '..' not in PurePosixPath(name).parts
                address = SITE_URL + quote(name, safe='/') + f"?recovery={proof['recovery_run']}-{attempt}"
                with opener.open(Request(address, headers={'Cache-Control': 'no-cache'}), timeout=12) as response:
                    payload[name] = response.read(1_000_001)
                checks[name] = sha256(payload[name]).hexdigest()
                if checks[name] != digest:
                    raise ValueError(f'Published file still differs: {name}')
            break
        except (OSError, ValueError):
            if attempt == 11:
                raise
            sleep(5)

    public_receipt = json.loads(payload[RECEIPT])
    assert public_receipt == proof['expected_recovery_receipt']
    assert payload[RECEIPT] == release.json_bytes(public_receipt)
    deployed_at = planner.published_release(public_receipt, old, checks[MANIFEST], datetime.now(timezone.utc),
                                            planner.github_actions_json)
    assert deployed_at is not None, 'GitHub did not confirm publication of this exact payload'
    report = {**proof, 'site_url': SITE_URL, 'verified_pages_deployment_at': deployed_at.isoformat(),
              'published_file_sha256': checks, 'file_count': len(checks),
              'byte_identical_to_original': sum(checks[k] == proof['original_file_sha256'][k] for k in checks),
              'explained_receipt_change': RECEIPT, 'matches_restored_file_for_every_path': checks == expected}
    write_json(ROOT / 'live-proof/report.json', report)
    print(json.dumps(report, sort_keys=True))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('operation', choices=('prepare', 'seal', 'record', 'persist', 'select', 'recover', 'verify-live'))
    args = parser.parse_args()
    assert os.environ['GITHUB_REPOSITORY'] == LAB and os.environ['GITHUB_REF'] == 'refs/heads/main'
    subject = subject_directory()
    sys.path.insert(0, str(subject / 'scripts'))
    import refresh_release as release

    if args.operation == 'select':
        select_recovery()
    elif args.operation == 'verify-live':
        verify_live(release)
    else:
        {'prepare': prepare, 'seal': seal, 'record': record, 'persist': persist, 'recover': recover}[args.operation](subject, release)


if __name__ == '__main__':
    main()
