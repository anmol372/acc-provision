#!/usr/bin/env python3
"""Build ACC package bytes before any upload or status credential is available."""
import argparse
import json
from pathlib import Path
import re
import subprocess
import sys

PACKAGE_VERSION = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+(?:rc[1-9][0-9]*|\.post[1-9][0-9]*|\.dev[0-9]+)?")
IMAGE_KEYS = {
    'aci_containers_controller_version', 'aci_containers_host_version',
    'aci_containers_host_ovscni_version', 'aci_containers_operator_version',
    'aci_containers_webhook_version', 'aci_containers_certmanager_version',
    'cnideploy_version', 'openvswitch_version', 'opflex_agent_version',
}


def prepare(repo, route, release_tag, upstream_id, artifact_dir):
    if route.get('legacy_adapter') or route.get('mode') not in ('preview', 'production'):
        raise ValueError('package build requires an explicit publication mode')
    version = route['version']
    if not PACKAGE_VERSION.fullmatch(version):
        raise ValueError('invalid package version')
    rehearsal = route.get('rehearsal') is True
    if route['index'] != ('testpypi' if rehearsal or route['mode'] == 'preview' else 'pypi'):
        raise ValueError('package route index does not match its mode')
    if not re.fullmatch(r'[0-9a-f]+', upstream_id):
        raise ValueError('invalid upstream ID')
    repo, artifact_dir = Path(repo).resolve(), Path(artifact_dir).resolve()
    setup = repo / 'provision/setup.py'
    original = setup.read_text()
    version_pattern = r"(?m)^(\s*version\s*=\s*)['\"]([^'\"]+)['\"]"
    source, count = re.subn(version_pattern, rf"\g<1>'{version}'", original)
    if count != 1:
        raise ValueError('expected one package version declaration')
    setup.write_text(source)
    if rehearsal:
        import yaml

        original_version = re.search(version_pattern, original)[2]
        release_family = ".".join(original_version.split(".")[:2])
        versions = repo / 'provision/acc_provision/versions.yaml'
        # Base/version names used in a rehearsal need not exist in the product tree.
        source = versions.read_text()
        data = yaml.compose(source)
        families = next((value for key, value in data.value if key.value == "versions"), None)
        pins = next((value for key, value in families.value if key.value == release_family), None) if families else None
        if not isinstance(pins, yaml.MappingNode):
            raise ValueError("source release lacks the required rehearsal version family")
        image_pins = {key.value: value for key, value in pins.value if key.value in IMAGE_KEYS}
        if set(image_pins) != IMAGE_KEYS or any(not isinstance(value, yaml.ScalarNode) for value in image_pins.values()):
            raise ValueError("source release lacks the required rehearsal image references")
        image_tag = f"{release_tag}.{upstream_id}"
        if route['stream'] == 'z':
            image_tag += ".z"
        elif route['stream'] == 'rc':
            number = version.removeprefix(release_tag + "rc")
            if not re.fullmatch(r"[1-9][0-9]*", number):
                raise ValueError("RC package must use the selected release and RC number")
            image_tag += f".rc{number}"
        elif route['stream'] not in ('release', 'post'):
            raise ValueError("unknown rehearsal stream")
        for value in sorted(image_pins.values(), key=lambda pin: pin.start_mark.index, reverse=True):
            start, end = value.start_mark.index, value.end_mark.index
            source = source[:start] + image_tag + source[end:]
        versions.write_text(source)
        defaults = repo / 'provision/acc_provision/acc_provision.py'
        source, count = re.subn(r'("image_prefix":\s*)"noiro"', r'\1"quay.io/anmrasto"', defaults.read_text())
        if count != 1:
            raise ValueError("could not set the rehearsal registry prefix")
        defaults.write_text(source)
    elif route.get('stream', route.get('status_mode')) == 'rc':
        number = version.removeprefix(release_tag + "rc")
        if not re.fullmatch(r"[1-9][0-9]*", number):
            raise ValueError("RC package must use the selected release and RC number")
        versions = repo / 'provision/acc_provision/versions.yaml'
        image_tag = f'{release_tag}.{upstream_id}'
        source, count = re.subn(rf'(?m)^(\s*[^#:\n]+:\s*){re.escape(image_tag)}(?:\.rc{number})?[ \t]*$',
                                rf'\g<1>{image_tag}.rc{number}', versions.read_text())
        if not count:
            raise ValueError('RC package has no matching image pins')
        versions.write_text(source)
    elif route['mode'] == 'preview':
        if not route.get('development'):
            raise ValueError('preview must use a development package version')
        versions = repo / 'provision/acc_provision/versions.yaml'
        image_tag = f'{release_tag}.{upstream_id}'
        source, count = re.subn(rf'(?m)^(\s*[^#:\n]+:\s*){re.escape(image_tag)}(?:\.[^\s#]+)?[ \t]*$', rf'\g<1>{image_tag}.z', versions.read_text())
        if not count:
            raise ValueError('preview package has no matching image pins')
        versions.write_text(source)
    artifact_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run([sys.executable, 'setup.py', 'sdist', '--dist-dir', str(artifact_dir)], cwd=repo/'provision', check=True)
    artifact = artifact_dir / f'acc_provision-{version}.tar.gz'
    if not artifact.is_file():
        raise ValueError('expected package artifact was not built')
    return {'artifact': str(artifact), 'version': version, 'index': route['index']}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--repo',required=True)
    parser.add_argument('--route',required=True)
    parser.add_argument('--release-tag',required=True)
    parser.add_argument('--upstream-id',required=True)
    parser.add_argument('--artifact-dir',required=True)
    parser.add_argument('--output',required=True)
    args=parser.parse_args()
    result=prepare(args.repo,json.loads(Path(args.route).read_text()),args.release_tag,args.upstream_id,args.artifact_dir)
    Path(args.output).write_text(json.dumps(result,indent=2)+'\n')

if __name__=='__main__':main()
