import json
import struct

import pytest

from tools.prepare_robot_model import prepare


def glb(model, binary=b'\x00\x00\x80\x3f'):
    encoded = json.dumps(model).encode()
    encoded += b' ' * (-len(encoded) % 4)
    payload = struct.pack('<II', len(encoded), 0x4E4F534A) + encoded
    payload += struct.pack('<II', len(binary), 0x004E4942) + binary
    return struct.pack('<4sII', b'glTF', 2, 12 + len(payload)) + payload


def model():
    return {
        'asset': {'version': '2.0', 'generator': 'asset-test'},
        'scene': 0,
        'scenes': [{'nodes': [0, 1, 2, 3, 4]}],
        'nodes': [
            {'name': '_00_stackchan450_1', 'children': [3], 'mesh': 0},
            {'name': '_00_stackchan450_2'},
            {'name': '_00_stackchan450_3'},
            {'name': 'plane'},
            {'name': 'Camera', 'camera': 0},
        ],
        'meshes': [{'primitives': [{'attributes': {'POSITION': 0}}]}],
        'accessors': [{'componentType': 5126, 'count': 1, 'type': 'SCALAR', 'bufferView': 0}],
    }


def test_asset_build_retains_original_geometry_and_detaches_studio_helpers(tmp_path):
    source, destination = tmp_path / 'original model.glb', tmp_path / 'web model.glb'
    original = glb(model())
    source.write_bytes(original)
    prepare(source, destination)
    result = destination.read_bytes()
    size, kind = struct.unpack_from('<II', result, 12)
    rebuilt = json.loads(result[20:20 + size])
    assert kind == 0x4E4F534A
    assert len(result) == struct.unpack_from('<I', result, 8)[0]
    assert rebuilt['scenes'][0]['nodes'] == [0, 1, 2]
    assert rebuilt['nodes'][0]['children'] == []
    assert rebuilt['meshes'] == model()['meshes']
    assert rebuilt['accessors'] == model()['accessors']
    assert rebuilt['asset'] == model()['asset']
    assert result[20 + size:] == original[20 + struct.unpack_from('<I', original, 12)[0]:]
    assert source.read_bytes() == original


@pytest.mark.parametrize('data', [b'', b'glTF', struct.pack('<4sII', b'glTF', 2, 12), b'bad!' * 10])
def test_invalid_assets_do_not_overwrite_destination(tmp_path, data):
    source, destination = tmp_path / 'invalid.glb', tmp_path / 'output.glb'
    source.write_bytes(data)
    destination.write_bytes(b'existing model')
    with pytest.raises(ValueError):
        prepare(source, destination)
    assert destination.read_bytes() == b'existing model'


def test_missing_joint_fails_before_writing(tmp_path):
    source, destination = tmp_path / 'input.glb', tmp_path / 'output.glb'
    incomplete = model()
    incomplete['nodes'][1]['name'] = 'unrelated'
    source.write_bytes(glb(incomplete))
    with pytest.raises(ValueError, match='missing'):
        prepare(source, destination)
    assert not destination.exists()


def test_source_model_cannot_be_overwritten(tmp_path):
    source = tmp_path / 'original.glb'
    original = glb(model())
    source.write_bytes(original)
    with pytest.raises(ValueError, match='Source'):
        prepare(source, source)
    assert source.read_bytes() == original
