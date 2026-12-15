"""Check the staged native application, the actual installed payload and its immutable inputs."""
import hashlib
import json
import os
from pathlib import Path
import plistlib
import subprocess
import tempfile


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def verify():
    platform, target = os.environ['PLATFORM'], os.environ['TARGET']
    version = os.environ['VERSION'].removeprefix('v')
    stage = Path('dist') / f'eos-agent_{version}_{platform}'
    ext = '.exe' if platform.startswith('windows-') else ''
    if platform.startswith('darwin-'):
        bundle = stage / 'EOS Agent Beta.app'
        subprocess.run(['codesign', '--verify', '--deep', '--strict', str(bundle)], check=True)
        info = plistlib.loads((bundle / 'Contents/Info.plist').read_bytes())
        assert info['CFBundleIdentifier'] == 'com.eosaios.eos-app.beta'
        assert info['CFBundleShortVersionString'] == version
        assert [v['CFBundleURLSchemes'] for v in info['CFBundleURLTypes']] == [['eosagent-beta']]
        data = bundle / 'Contents/Resources'
        app = bundle / 'Contents/MacOS/eos-agent'
        helper = bundle / 'Contents/Helpers/eos-team'
    else:
        data = Path(os.environ['BETA_INSTALL'])
        app = data / ('eos-agent' + ext)
        helper = data / ('eos-team' + ext)
        for original in stage.rglob('*'):
            if original.is_file() and original.name != 'install.sh':
                assert sha(original) == sha(data / original.relative_to(stage)), original.name
    assert sha(helper) == json.loads((data / 'team/manifest.json').read_bytes())['sha256']
    root = data / 'core' / target
    core = (root / ('eos-core' + ext)).resolve(strict=True)
    assert sha(core) == sha(Path('core') / target / core.name)
    assert sha(root / 'manifest.json') == sha(Path('core') / target / 'manifest.json')
    batch = json.loads(Path('../eos-core-rs/catalogs/beta/model-catalog-manifest.json').read_bytes())
    fields = ('schema_version', 'sha256', 'models_sha256', 'revision', 'source_revision', 'sequence',
              'generated_at', 'source_fetched_at', 'attribution')
    assert json.loads((root / 'model-catalog-manifest.json').read_bytes()) == {k: batch[k] for k in fields}
    assert sha(root / 'MODEL-CATALOG-LICENSE.txt') == sha(Path('../eos-core-rs/catalogs/beta/MODELS-DEV-LICENSE'))
    embedded = json.loads(subprocess.check_output([core, '--model-catalog-manifest']))
    assert embedded['authority'] == 'https://api.eosaios.com'
    assert all(embedded[key] == batch[key] for key in ('sha256', 'revision', 'source_revision', 'sequence'))
    identity = subprocess.check_output(['go', 'version', '-m', str(app)], text=True)
    source = subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip()
    assert 'vcs.revision=' + source in identity and '-tags=eos_noembed,production' in identity
    with tempfile.TemporaryDirectory() as t:
        report = Path(t) / 'upgrade.json'
        subprocess.run(['python3', 'scripts/verify_legacy_upgrade.py', '--core', core, '--manifest', root / 'manifest.json', '--out', report], check=True)
        subprocess.run(['python3', 'tools/probe-model-proxy.py', '--core', core, '--out', Path(t) / 'proxy'], check=True)
        proxy = json.loads((Path(t) / 'proxy/result.json').read_bytes())
        assert proxy['no_cloud_requests'] and len(proxy['requests']) == 27
        subprocess.run(['python3', 'tools/probe-model-capabilities.py', '--core', core, '--out', Path(t) / 'capabilities'], check=True)
        result = json.loads(report.read_bytes())
        assert result['passed'] and result['core_sha256'] == sha(core)
    env = dict(os.environ, EOS_TURN_CONTRACT_CORE=str(core))
    subprocess.run(['go', 'test', './internal/app', '-count=1', '-run',
                    '^Test(Beta|StableChannel|PackagedTurnMessageRPCContract|ComposerInputBudget|.*UpdateChannel)'], env=env, check=True)
    asset = Path(str(stage) + '.tar.gz')
    if ext:
        asset = Path('dist') / f'eos-agent-setup-v{version}.exe'
    proof = dict(channel='beta', platform=platform, version=version, source=source,
                 catalog=embedded['sha256'], core=sha(core), team=sha(helper), application=sha(app), archive=sha(asset))
    (Path('dist') / f'beta-proof-{platform}.json').write_text(json.dumps(proof, indent=2))


if __name__ == '__main__':
    verify()
